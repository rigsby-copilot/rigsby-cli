"""Talking to Rigsby in Slack: Socket Mode on the laptop, with fake Slack and a fake run."""

import json
import queue
import threading
import time

import pytest

from rigsby_client import connector_keys as keys
from rigsby_client.server_link import save_settings
from rigsby_client.slack_agent import SlackAgent
from rigsby_core.models.task import Task, TaskStatus

USER, BOT, APP = "xoxp-1111-2222-usersecret", "xoxb-1111-2222-botsecret", "xapp-1-A111-2222-appsecret"
ME, SOMEONE = "U_ME", "U_OTHER"


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


class FakeSocket:
    """Socket Mode: messages pushed in by the test, acks recorded."""

    def __init__(self):
        self.incoming: queue.Queue = queue.Queue()
        self.sent = []

    def __iter__(self):
        while True:
            item = self.incoming.get()
            if item is None:
                return
            yield json.dumps(item)

    def send(self, text):
        self.sent.append(json.loads(text))

    def close(self):
        self.incoming.put(None)


class FakeSlack:
    def __init__(self):
        self.calls = []
        self.socket = FakeSocket()

    def api(self, method, token, params=None):
        self.calls.append((method, token, params or {}))
        if method == "auth.test":
            assert token == USER
            return {"ok": True, "user_id": ME}
        if method == "apps.connections.open":
            assert token == APP
            return {"ok": True, "url": "wss://wss.slack.example/link"}
        return {"ok": True}

    def said(self):
        return [p["text"] for m, token, p in self.calls if m == "chat.postMessage" and token == BOT]


def event(text, user=ME, thread=None, n=[0]):
    n[0] += 1
    body = {"type": "message", "channel_type": "im", "channel": "D1", "user": user, "text": text, "ts": f"10.{n[0]}"}
    if thread:
        body["thread_ts"] = thread
    return {"envelope_id": f"e{n[0]}", "type": "events_api", "payload": {"event": body}}


@pytest.fixture()
def slack(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    save_settings("wss://rigsby.example", b"k" * 32, "you@example.com", "Asha")
    keys.set_slack(user_token=USER, bot_token=BOT, app_token=APP)
    return FakeSlack()


def agent_for(slack, run):
    agent = SlackAgent(link=None, api=slack.api, connect=lambda url: slack.socket, run=run, busy=lambda: False)
    agent.start()
    assert wait_for(lambda: agent.state == "connected")
    return agent


def finished(text, summary, status=TaskStatus.COMPLETED):
    task = Task(objective=text, max_steps=1)
    task.finish(status, summary)
    return task


def test_your_message_starts_a_run_and_the_result_is_the_reply(slack):
    runs = []
    agent = agent_for(slack, lambda text, ui, cancel: runs.append(text) or finished(text, "Ordered the milk."))
    slack.socket.incoming.put(event("order milk on blinkit"))
    assert wait_for(lambda: slack.said())
    assert runs == ["order milk on blinkit"]
    assert slack.said() == ["*Done.* Ordered the milk."]
    assert {"envelope_id": "e1"} in slack.socket.sent        # acknowledged
    agent.stop()


def test_nobody_else_can_command_your_rigsby(slack):
    runs = []
    agent = agent_for(slack, lambda text, ui, cancel: runs.append(text) or finished(text, "x"))
    slack.socket.incoming.put(event("unlock my phone", user=SOMEONE))
    assert wait_for(lambda: slack.said())
    assert runs == [] and "only takes commands" in slack.said()[0]
    agent.stop()


def test_approvals_are_answered_in_the_thread(slack):
    answers = []

    def run(text, ui, cancel):
        answers.append(ui.confirm("Slack message to Ravi: “late”", ["sends a Slack message as you"]))
        answers.append(ui.ask("Which store?"))
        return finished(text, "Sent.")

    agent = agent_for(slack, run)
    first = event("tell ravi i'm late")
    thread = first["payload"]["event"]["ts"]
    slack.socket.incoming.put(first)
    assert wait_for(lambda: any("Approve?" in t for t in slack.said()))
    slack.socket.incoming.put(event("yes", thread=thread))
    assert wait_for(lambda: any("Which store?" in t for t in slack.said()))
    slack.socket.incoming.put(event("the one near home", thread=thread))
    assert wait_for(lambda: "*Done.* Sent." in slack.said())
    assert answers == [True, "the one near home"]
    agent.stop()


def test_stop_in_the_thread_cancels_the_run(slack):
    started = threading.Event()

    def run(text, ui, cancel):
        started.set()
        cancel.wait(5)
        return finished(text, "Cancelled by the user.", TaskStatus.CANCELLED)

    agent = agent_for(slack, run)
    first = event("do a long thing")
    slack.socket.incoming.put(first)
    assert started.wait(5)
    slack.socket.incoming.put(event("stop", thread=first["payload"]["event"]["ts"]))
    assert wait_for(lambda: "*Stopped.* Cancelled by the user." in slack.said())
    agent.stop()


def test_without_all_three_tokens_it_stays_off(tmp_path, monkeypatch):
    monkeypatch.setenv("RIGSBY_HOME", str(tmp_path))
    save_settings("wss://rigsby.example", b"k" * 32, "you@example.com", "Asha")
    keys.set_slack(user_token=USER, bot_token=BOT)            # no app token: no Socket Mode
    fake = FakeSlack()
    agent = SlackAgent(link=None, api=fake.api, connect=lambda url: fake.socket, busy=lambda: False).start()
    time.sleep(0.2)
    assert agent.state == "off" and fake.calls == []
    agent.stop()
