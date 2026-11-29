"""Talk to Rigsby in Slack: the profile's Slack agent app, over Socket Mode, from this laptop.

The background process (`rigsby start`) opens a Socket Mode connection with the app token (xapp-),
which never leaves this laptop. Slack then sends the app's events here, not to any public URL, so
the app needs no signing secret, client secret or request URL. When you message the app (its agent
pane or its DMs), this laptop starts a run on the server with your words, as if you had typed them.
The run's approvals and questions come back to the same Slack thread, where you answer them, and the
result is the reply. "stop" in the thread cancels the run.

Only you can command it: a message counts only if it comes from the Slack user the user token
(xoxp-) belongs to. Everyone else gets a short refusal. Replies are posted with the bot token (xoxb-).

Several laptops may hold a connection at once; Slack hands each event to one of them.
"""

from __future__ import annotations

import html
import json
import threading
import urllib.error
import urllib.request
from typing import Any, Callable

from rigsby_client import connector_keys
from rigsby_core.models.task import Task, TaskStatus

API = "https://slack.com/api/"
ANSWER_TIMEOUT_S = 300.0
RETRY_S = 30.0
YES = {"yes", "y", "approve", "approved", "ok", "okay", "go", "go ahead", "send", "send it", "do it", "sure", "👍"}
STOP = {"stop", "cancel", "abort"}


class SlackApiError(Exception):
    pass


def slack_api(method: str, token: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(API + method, data=json.dumps(params or {}).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=20) as res:
            data = json.loads(res.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:   # never the token
        raise SlackApiError(f"couldn't reach Slack ({type(e).__name__})") from e
    if not data.get("ok"):
        raise SlackApiError(str(data.get("error") or "not ok"))
    return data


def _connect(url: str):
    from websockets.sync.client import connect

    return connect(url, open_timeout=15, close_timeout=2, ping_interval=None)


def _text(event: dict[str, Any]) -> str:
    return html.unescape(str(event.get("text") or "")).strip()


class SlackUI:
    """A run's approvals and questions, asked in the Slack thread that started it."""

    def __init__(self, agent: "SlackAgent", channel: str, thread: str, cancel: threading.Event):
        self.agent, self.channel, self.thread, self.cancel = agent, channel, thread, cancel
        self._answer: str | None = None
        self._answered = threading.Event()
        self._waiting = False

    # what the server sends while the run goes on
    def info(self, message: str) -> None:
        pass

    def decision(self, step, decision) -> None:
        progress = str(getattr(decision, "progress", "") or "").strip()
        self.agent.status(self.channel, self.thread, (progress[:60] + "…") if progress else "is working…")

    def result(self, step) -> None:
        pass

    # what it asks
    def confirm(self, description: str, reasons: list[str]) -> bool:
        why = f" ({'; '.join(reasons)})" if reasons else ""
        answer = self._wait(f"*Approve?* {description}{why}\nReply *yes* to go ahead; anything else declines.")
        return answer is not None and answer.strip().lower().rstrip(".!") in YES

    def ask(self, question: str) -> str:
        return self._wait(question) or ""

    def _wait(self, text: str) -> str | None:
        self._answer, self._waiting = None, True
        self._answered.clear()
        self.agent.say(self.channel, self.thread, text)
        self.agent.status(self.channel, self.thread, "is waiting for you…")
        self._answered.wait(ANSWER_TIMEOUT_S)
        self._waiting = False
        if self._answer is None:
            self.agent.say(self.channel, self.thread, "No answer in 5 minutes, so I took that as a no.")
        return self._answer

    def deliver(self, text: str) -> bool:
        """A message in the thread: the answer if one is awaited."""
        if not self._waiting:
            return False
        self._answer = text
        self._answered.set()
        return True


class SlackAgent:
    def __init__(self, link, *, api: Callable[..., dict[str, Any]] = slack_api, connect: Callable[[str], Any] = _connect,
                 run: Callable[[str, Any, threading.Event], Task] | None = None,
                 busy: Callable[[], bool] | None = None, keys=connector_keys):
        self.link = link
        self.api, self.connect, self.keys = api, connect, keys
        self.run = run or self._remote_run
        self.busy = busy or (lambda: getattr(link, "active_run", None) is not None)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: dict[tuple[str, str], SlackUI] = {}   # (channel, thread) -> its run's UI
        self._owner = ""
        self._ws = None
        self.state = "off"

    # --- the connection ----------------------------------------------------------------------

    def start(self) -> "SlackAgent":
        threading.Thread(target=self._loop, daemon=True, name="rigsby-slack-agent").start()
        return self

    def stop(self) -> None:
        self._stop.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    def _tokens(self) -> tuple[str, str, str]:
        slack = self.keys.load().get("slack") or {}
        return self.keys.slack_app_token(), str(slack.get("bot_token") or ""), str(slack.get("user_token") or "")

    def _loop(self) -> None:
        reported = ""
        while not self._stop.is_set():
            app, bot, user = self._tokens()
            if not (app and bot and user):
                self.state = "off"   # set up later with `rigsby slack setup`: picked up without a restart
                self._stop.wait(RETRY_S)
                continue
            try:
                self._owner = str(self.api("auth.test", user).get("user_id") or "")
                url = str(self.api("apps.connections.open", app).get("url") or "")
                if not (self._owner and url.startswith("wss://")):
                    raise SlackApiError("Slack didn't give a Socket Mode address")
                self._serve(url)
                reported = ""
            except Exception as e:  # noqa: BLE001 - keep trying; say why once
                self.state = f"not connected: {e}"
                if str(e) != reported:
                    print(f"! Slack agent: {e}", flush=True)
                    reported = str(e)
                self._stop.wait(RETRY_S)

    def _serve(self, url: str) -> None:
        ws = self._ws = self.connect(url)
        try:
            self.state = "connected"
            for raw in ws:
                if self._stop.is_set():
                    return
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if message.get("type") == "disconnect":   # Slack rotates connections; open a new one
                    return
                if message.get("envelope_id"):
                    ws.send(json.dumps({"envelope_id": message["envelope_id"]}))   # ack first, within 3 s
                    if message.get("type") == "events_api":
                        event = (message.get("payload") or {}).get("event") or {}
                        threading.Thread(target=self.handle, args=(event,), daemon=True,
                                         name="rigsby-slack-event").start()
        finally:
            self._ws = None
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

    # --- Slack ---------------------------------------------------------------------------------

    def say(self, channel: str, thread: str, text: str) -> None:
        bot = self._tokens()[1]
        try:
            self.api("chat.postMessage", bot, {"channel": channel, "thread_ts": thread, "text": text[:3900]})
        except SlackApiError as e:
            print(f"! Slack agent couldn't reply: {e}", flush=True)

    def status(self, channel: str, thread: str, status: str) -> None:
        """The agent pane's "is working…" line (needs assistant:write; skipped quietly without it)."""
        try:
            self.api("assistant.threads.setStatus", self._tokens()[1],
                     {"channel_id": channel, "thread_ts": thread, "status": status})
        except SlackApiError:
            pass

    # --- events --------------------------------------------------------------------------------

    def handle(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "assistant_thread_started":
            thread = event.get("assistant_thread") or {}
            if thread.get("user_id") == self._owner and thread.get("channel_id") and thread.get("thread_ts"):
                self.say(thread["channel_id"], thread["thread_ts"],
                         "Hi! Tell me what to do, the same as you'd say it to Rigsby on your laptop.")
            return
        if kind != "message" or event.get("subtype") or event.get("bot_id") or event.get("channel_type") != "im":
            return
        channel, thread, text = str(event.get("channel") or ""), str(event.get("thread_ts") or event.get("ts") or ""), _text(event)
        if not (channel and thread and text):
            return
        if event.get("user") != self._owner:
            self.say(channel, thread, "This Rigsby only takes commands from the person who set it up.")
            return
        with self._lock:
            ui = self._threads.get((channel, thread))
        if ui is not None:
            if ui.deliver(text):
                return
            if text.lower().rstrip(".!") in STOP:
                ui.cancel.set()
                self.say(channel, thread, "Stopping after the current step.")
                return
            self.say(channel, thread, "I'm still on it. Say *stop* to cancel.")
            return
        if self.busy():
            self.say(channel, thread, "Rigsby is busy with another task right now. Try again when it's done.")
            return
        self._start(channel, thread, text)

    def _start(self, channel: str, thread: str, text: str) -> None:
        cancel = threading.Event()
        ui = SlackUI(self, channel, thread, cancel)
        with self._lock:
            self._threads[(channel, thread)] = ui
        self.status(channel, thread, "is working…")
        try:
            task = self.run(text, ui, cancel)
            mark = {TaskStatus.COMPLETED: "Done", TaskStatus.CANCELLED: "Stopped"}.get(task.status, "Couldn't finish")
            self.say(channel, thread, f"*{mark}.* {task.summary or ''}".strip())
        except Exception as e:  # noqa: BLE001 - always end the thread with an answer
            self.say(channel, thread, f"Rigsby hit an error ({type(e).__name__}).")
        finally:
            self.status(channel, thread, "")
            with self._lock:
                self._threads.pop((channel, thread), None)

    def _remote_run(self, text: str, ui: SlackUI, cancel: threading.Event) -> Task:
        from rigsby_client.server_link import remote_run

        return remote_run(self.link, text, ui, cancel=cancel, source="slack")


def attach(link, **kwargs: Any) -> SlackAgent:
    """The background process: talk to Rigsby in Slack once `rigsby slack setup` has the three tokens."""
    return SlackAgent(link, **kwargs).start()

