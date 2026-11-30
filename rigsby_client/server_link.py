"""The laptop's connection to the Rigsby server.

The laptop dials out to the server (wss://…/ws/laptop), proves it holds its pairing key
(rigsby/handshake.py) and then talks over the sealed channel (rigsby/channel.py):

* `remote_run()` starts a run on the server and drives a local UserInterface (terminal or overlay)
  from the run's events, answering the server's approval and question requests.
* `RemotePhoneConnection` sends phone commands through the server, so `Phone` and the CLI's phone
  commands work unchanged.

The server's URL is fixed when the client is built (`server_url()`); `rigsby setup` signs this laptop
in there once and keeps its key in config_dir()/server.json (mode 0600), so later commands just work.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from websockets.sync.client import connect as ws_connect

from rigsby_core import config
from rigsby_core.models.decision import decision_from_json
from rigsby_core.channel import ChannelClosed, Peer, RemoteError
from rigsby_core.handshake import HandshakeError, device_side
from rigsby_core.models.task import Step, Task, TaskStatus
from rigsby_core import crypto
from rigsby_core.connection import CommandError, OperatorAuthError, OperatorError, OperatorUnreachable

def _version() -> str:
    """The installed `rigsby` package's version (sent in the handshake, for the server's logs)."""
    from importlib import metadata

    try:
        return metadata.version("rigsby")
    except metadata.PackageNotFoundError:
        return "0.0.0+source"


VERSION = _version()
MAX_MESSAGE = 32 * 1024 * 1024
STATUS_POLL_SECONDS = 5.0


DEFAULT_SERVER_URL = "https://server.rigsby.rahulbaradol.in"


def server_url() -> str:
    """The Rigsby server `rigsby setup` signs in to by default: set at build time from RIGSBY_SERVER_URL
    (client/hatch_build.py writes it into rigsby_client/_build.py). RIGSBY_SERVER_URL in the environment
    overrides it, and `rigsby setup --server URL` picks another server (kept in server.json after that)."""
    url = os.environ.get("RIGSBY_SERVER_URL", "").strip()
    if not url:
        try:
            from rigsby_client._build import SERVER_URL as url  # type: ignore[no-redef]
        except ImportError:
            url = DEFAULT_SERVER_URL
    return normalize_url(url or DEFAULT_SERVER_URL)


def display_url(url: str) -> str:
    """wss://host -> https://host, for people."""
    return "https://" + url[6:] if url.startswith("wss://") else "http://" + url[5:] if url.startswith("ws://") else url


class ServerUnavailable(OperatorError):
    """The laptop cannot reach (or is not connected to) the Rigsby server."""


@dataclass
class ServerSettings:
    url: str
    key_b64: str
    key_id: str
    paired_at: float
    email: str = ""
    user_name: str = ""   # what you're called: your bots are "<name> (rigsby)" (`rigsby setup` asks)

    @property
    def key(self) -> bytes:
        return crypto.unb64(self.key_b64)


def settings_path() -> Path:
    return config.config_dir() / "server.json"


def load_settings() -> ServerSettings | None:
    path = settings_path()
    if not path.exists():
        return None
    try:
        return ServerSettings(**json.loads(path.read_text()))
    except (ValueError, TypeError):
        return None


MAX_USER_NAME = 25   # "<name> (rigsby)" must fit a Slack app name (35 characters)


def clean_user_name(name: str) -> str:
    return " ".join(str(name or "").split())[:MAX_USER_NAME].strip()


def save_settings(url: str, key: bytes, email: str = "", user_name: str = "") -> Path:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    settings = ServerSettings(normalize_url(url), crypto.b64(key), crypto.key_id(key), time.time(), email,
                              clean_user_name(user_name))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(asdict(settings), f, indent=2)
    os.chmod(path, 0o600)
    return path


def set_user_name(name: str) -> ServerSettings:
    """Rename yourself without signing in again (the key and the rest stay)."""
    settings = load_settings()
    if settings is None:
        raise ValueError("This laptop isn't signed in yet: rigsby setup")
    settings.user_name = clean_user_name(name)
    path = settings_path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(asdict(settings), f, indent=2)
    return settings


def forget_settings() -> bool:
    path = settings_path()
    if path.exists():
        path.unlink()
        return True
    return False


def normalize_url(url: str) -> str:
    """`https://host`, `wss://host`, `host:8770` -> the server's base WebSocket URL, no trailing slash."""
    url = url.strip()
    if url.startswith("https://"):
        url = "wss://" + url[len("https://"):]
    elif url.startswith("http://"):
        url = "ws://" + url[len("http://"):]
    elif not url.startswith(("ws://", "wss://")):
        url = "ws://" + url
    url = url.rstrip("/")  # after the scheme, so a bare "wss://" is not read as a host
    for suffix in ("/ws/laptop", "/ws/phone"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def clean_server_url(text: str) -> str:
    """A server given to `rigsby setup --server`: https://host, wss://host or host (-> wss://host), with an
    optional :port. Plain ws:// / http:// only for this machine or a private network (the sign-in code
    crosses it)."""
    import ipaddress
    from urllib.parse import urlsplit

    text = str(text or "").strip()
    if not text:
        raise ValueError("Give the server's address, e.g. https://rigsby.example.com")
    if "://" not in text:
        text = "wss://" + text
    url = normalize_url(text)
    parts = urlsplit(url)
    if parts.scheme not in ("ws", "wss") or not parts.hostname or parts.path not in ("", "/") or parts.query \
            or parts.fragment or parts.username or parts.password:
        raise ValueError(f"{text} isn't a server address; use e.g. https://rigsby.example.com or wss://host:8770")
    if parts.scheme == "ws":
        host = parts.hostname
        try:
            private = ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
        except ValueError:
            private = host == "localhost" or host.endswith(".local")
        if not private:
            raise ValueError("Use https:// (or wss://) for a server on the internet; plain http:// and ws:// are "
                             "only for this machine or your own network.")
    return url


def enroll(url: str | None, email: str, ask_code, name: str | None = None) -> bytes:
    """Signs this laptop in with an emailed code (rigsby_core/enroll.py); returns its new key."""
    import platform

    from rigsby_core.enroll import device_side

    url = normalize_url(url or server_url())
    try:
        ws = ws_connect(url + "/ws/enroll", open_timeout=10, close_timeout=2)
    except Exception as e:  # noqa: BLE001
        raise ServerUnavailable(f"Cannot reach the Rigsby server at {url}: {e}") from e
    try:
        return device_side(ws, role="laptop", email=email, name=name or platform.node().split(".")[0] or "laptop",
                           version=VERSION, ask_code=ask_code)
    finally:
        ws.close()


class ServerLink:
    """One connection to the server. `keep_connected()` turns it into a self-healing link (for the
    long-running voice listener); otherwise a lost connection stays lost."""

    def __init__(self, settings: ServerSettings):
        self.settings = settings
        self._peer: Peer | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.connected_changed = threading.Condition()
        self.active_run: "RemoteRun | None" = None
        # Answers approvals and questions when no run started here is active (e.g. after a restart).
        self.fallback_ui = None
        self.on_state: Callable[[bool, str], None] | None = None  # (connected, message)
        self.auto_reconnect = False
        # Memory sync (memory_sync.py): this device's repo answers the server; a conflict calls this.
        self.on_memory_conflict: Callable[[], None] | None = None
        self.sync_on_connect = True
        # Shared clipboard: text another device sent is put on this clipboard, then this is called (from, text).
        self.on_clipboard: Callable[[str, str], None] | None = None
        # A message arrived on the locked phone (its app's name, nothing else): offer to show it.
        self.on_phone_message: Callable[[str], None] | None = None
        self.memory_repo_factory = None  # default: this laptop's repo (tests give each link its own)
        self.run_history = None  # run_history.RunHistory; only the background process keeps run history
        # Claude Code jobs (jobs.py): only the background process takes them, so short commands don't.
        self.jobs = None
        self.rooms = None  # rooms.py: only the background process takes part in rooms
        self.connector_keys = None  # () -> the Slack/GitHub/Atlas keys to lend a run (default: connector_keys.py)
        self.on_job_changed: Callable[[dict[str, Any]], None] | None = None  # a job changed on another laptop
        self.on_signed_out: Callable[[], None] | None = None  # the server signed this laptop out (account.py)

    @classmethod
    def open(cls, settings: ServerSettings | None = None, sync: bool = True) -> "ServerLink":
        """Connects now. `sync=False` for short commands: the background process (`rigsby start`) syncs memory."""
        settings = settings or load_settings()
        if settings is None:
            raise ServerUnavailable("This laptop is not set up yet. Run: rigsby setup")
        link = cls(settings)
        link.sync_on_connect = sync
        link.connect()
        return link

    # --- connecting ---------------------------------------------------------------------------------

    def connect(self) -> None:
        url = self.settings.url + "/ws/laptop"
        try:
            ws = ws_connect(url, max_size=MAX_MESSAGE, open_timeout=10, ping_interval=25, ping_timeout=20,
                            close_timeout=2)
        except Exception as e:  # noqa: BLE001 - DNS, refused, TLS, timeouts
            raise ServerUnavailable(f"Cannot reach the Rigsby server at {self.settings.url}: {e}") from e
        try:
            challenge = device_side(ws, "laptop", self.settings.key, VERSION)
        except HandshakeError as e:
            ws.close()
            raise ServerUnavailable(f"The Rigsby server refused this laptop: {e}. Sign in again: rigsby setup") from e
        from rigsby_client import connector_keys
        from rigsby_client.memory_sync import MemoryHandlers, announce, open_repo

        memory = MemoryHandlers(self.memory_repo_factory or (lambda: open_repo(self.settings.email)),
                                on_conflict=self._memory_conflict, rooms=self.rooms)
        peer = Peer(ws, self.settings.key, challenge, sending="up", receiving="down",
                    handlers={"ui.confirm": self._confirm, "ui.ask": self._ask, **memory.handlers(),
                              "connectors.get": lambda p: (self.connector_keys or connector_keys.for_server)(),
                              **(self.jobs.handlers() if self.jobs is not None else {}),
                              **(self.rooms.handlers() if self.rooms is not None else {}),
                              **(self.run_history.handlers() if self.run_history is not None else {})},
                    on_event=self._event, on_close=self._closed)
        with self._lock:
            self._peer = peer
        peer.start()
        self._state(True, f"Connected to {self.settings.url}")
        if self.sync_on_connect:
            threading.Thread(target=announce, args=(self,), daemon=True, name="rigsby-memory-sync").start()
        if self.jobs is not None:
            threading.Thread(target=self._catch_up_jobs, daemon=True, name="rigsby-jobs-catch-up").start()
        if self.rooms is not None:
            threading.Thread(target=self.rooms.sync_all, daemon=True, name="rigsby-rooms-sync").start()
        if self.run_history is not None:
            threading.Thread(target=self._sync_runs, daemon=True, name="rigsby-runs-sync").start()

    def _sync_runs(self) -> None:
        """Catch up on runs that ended while this laptop was offline (the server copies them from another laptop)."""
        try:
            self.request("runs.sync", {}, timeout=30)
        except Exception:  # noqa: BLE001 - an older server, or offline again: the next connect tries again
            pass

    def _memory_conflict(self) -> None:
        if self.on_memory_conflict is not None:
            self.on_memory_conflict()
        else:
            print("\nRigsby's memory changed on two devices in the same place. Resolve it with: rigsby memory resolve",
                  flush=True)

    def keep_connected(self) -> None:
        """Reconnect in the background whenever the connection drops, with backoff."""
        self.auto_reconnect = True

        def loop() -> None:
            delay = 1.0
            while not self._stop.is_set() and self.auto_reconnect:   # off once signed out by the server
                if self.connected:
                    with self.connected_changed:
                        self.connected_changed.wait(5.0)
                    delay = 1.0
                    continue
                try:
                    self.connect()
                    delay = 1.0
                except ServerUnavailable as e:
                    self._state(False, str(e))
                    self._stop.wait(delay)
                    delay = min(delay * 2, 30.0)

        threading.Thread(target=loop, name="rigsby-server-link", daemon=True).start()

    @property
    def connected(self) -> bool:
        peer = self._peer
        return peer is not None and not peer.closed.is_set()

    def wait_connected(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self.connected_changed:
            while not self.connected:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.connected_changed.wait(remaining)
        return True

    def close(self) -> None:
        self._stop.set()
        peer = self._peer
        if peer is not None:
            peer.close()

    def _closed(self, peer: Peer) -> None:
        with self._lock:
            if self._peer is peer:
                self._peer = None
        if not self._stop.is_set():
            self._state(False, "Lost the connection to the Rigsby server")

    def _state(self, connected: bool, message: str) -> None:
        with self.connected_changed:
            self.connected_changed.notify_all()
        if self.on_state is not None:
            try:
                self.on_state(connected, message)
            except Exception:  # noqa: BLE001
                pass

    # --- requests -------------------------------------------------------------------------------------

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        peer = self._peer
        if peer is None or peer.closed.is_set():
            raise ServerUnavailable("Not connected to the Rigsby server")
        try:
            return peer.request(method, params, timeout=timeout)
        except ChannelClosed as e:
            raise ServerUnavailable(f"Lost the connection to the Rigsby server: {e}") from e
        except TimeoutError as e:
            raise ServerUnavailable(f"The Rigsby server did not answer {method}: {e}") from e

    def notify(self, name: str, params: dict[str, Any] | None = None) -> None:
        peer = self._peer
        if peer is None or peer.closed.is_set():
            raise ServerUnavailable("Not connected to the Rigsby server")
        try:
            peer.notify(name, params)
        except ChannelClosed as e:
            raise ServerUnavailable(f"Lost the connection to the Rigsby server: {e}") from e

    def _catch_up_jobs(self) -> None:
        """Copies of the other laptops' jobs, for changes missed while this laptop was offline."""
        try:
            listing = self.request("jobs.list", {}, timeout=60) or {}
        except Exception:  # noqa: BLE001 - an older server, or offline again
            return
        for job in listing.get("jobs") or []:
            if isinstance(job, dict) and job.get("laptop") != self.settings.key_id and self.jobs is not None:
                self.jobs.remember(job)

    def take_rooms(self, rooms) -> None:
        """Lets this laptop take part in its profile's rooms (rooms.py); call before connecting."""
        self.rooms = rooms
        rooms.link = self

    def take_jobs(self, jobs) -> None:
        """Lets this laptop run Claude Code jobs (jobs.py) while this link lives; call before connecting."""
        self.jobs = jobs
        jobs.on_change = lambda job: self.notify("job.changed", {"job": job.to_json()})
        self.on_job_changed = jobs.remember  # a copy of other laptops' jobs (jobs.attach adds to this)

    # --- from the server ------------------------------------------------------------------------------

    def _ui(self, run_id: str | None):
        run = self.active_run
        if run is not None and run.accepts(run_id):
            return run.ui
        return self.fallback_ui

    def _ui_for(self, run_id: str | None):
        ui = self._ui(run_id)
        if ui is not None and ui is self.fallback_ui and hasattr(ui, "begin"):
            ui.begin(run_id)   # a run started elsewhere: Stop cancels that run
        return ui

    def _confirm(self, p: dict[str, Any]) -> dict[str, Any]:
        ui = self._ui_for(p.get("run_id"))
        if ui is None:
            raise RemoteError("no_ui", "This laptop has nowhere to show the approval")
        action, reasons = str(p.get("action", "")), list(p.get("reasons") or [])
        if not p.get("biometric"):
            return {"approved": bool(ui.confirm(action, reasons))}
        # Drawing the phone's unlock pattern: approve, then confirm with a fingerprint here (biometric.py).
        from rigsby_client import biometric

        has_reader = biometric.available()
        if has_reader:
            reasons = [*reasons, "you'll confirm with your fingerprint on this laptop"]
        approved = bool(ui.confirm(action, reasons))
        return {"approved": biometric.approve(approved, f"Rigsby: {action}", check_available=lambda: has_reader)}

    def _ask(self, p: dict[str, Any]) -> dict[str, Any]:
        ui = self._ui_for(p.get("run_id"))
        if ui is None:
            raise RemoteError("no_ui", "This laptop has nowhere to show the question")
        return {"answer": str(ui.ask(str(p.get("question", ""))))}

    def _clipboard_received(self, sender: str, text: str) -> None:
        if text:
            threading.Thread(target=_set_clipboard, args=(self, sender, text), daemon=True,
                             name="rigsby-clipboard").start()

    def _signed_out(self, reason: str) -> None:
        _signed_out_impl(self, reason)

    def _event(self, name: str, p: dict[str, Any]) -> None:
        if name == "account.signed_out":
            threading.Thread(target=self._signed_out, args=(str(p.get("reason") or ""),), daemon=True,
                             name="rigsby-signed-out").start()
            return
        if name == "clip.received":
            self._clipboard_received(str(p.get("from") or "another device"), str(p.get("text") or ""))
            return
        if name == "phone.message":
            if self.on_phone_message is not None:
                self.on_phone_message(str(p.get("app") or "")[:30])
            return
        if name == "job.changed":
            if self.on_job_changed is not None and isinstance(p.get("job"), dict):
                self.on_job_changed(p["job"])
            return
        run = self.active_run
        if run is None or not run.accepts(p.get("run_id")):
            if name == "run.finished" and hasattr(self.fallback_ui, "finished"):
                task = p.get("task") or {}
                self.fallback_ui.finished(p.get("run_id"), str(task.get("status") or ""), str(task.get("summary") or ""))
            return
        if name == "ui.info":
            run.ui.info(str(p.get("message", "")))
        elif name == "ui.decision":
            run.ui.decision(Step.from_json(p["step"]), decision_from_json(p["decision"]))
        elif name == "ui.result":
            run.ui.result(Step.from_json(p["step"]))
        elif name == "run.finished":
            run.finish(Task.from_json(p["task"]))


def _signed_out_impl(link: "ServerLink", reason: str) -> None:
    from rigsby_client import account

    link.auto_reconnect = False   # its key is gone on the server too
    account.signed_out_by_server(reason, link.settings.email)
    if link.on_signed_out is not None:
        try:
            link.on_signed_out()
        except Exception:  # noqa: BLE001
            pass


def _set_clipboard(link: "ServerLink", sender: str, text: str) -> None:
    from rigsby_client import clipboard

    try:
        clipboard.write(text)
    except Exception as e:  # noqa: BLE001 - no clipboard tool, or it failed
        print(f"! Clipboard from {sender} not set: {e}", flush=True)
        return
    print(f"· Clipboard from {sender}: {clipboard.preview(text, 40)}", flush=True)
    if link.on_clipboard is not None:
        try:
            link.on_clipboard(sender, text)
        except Exception:  # noqa: BLE001
            pass


class RemoteRun:
    def __init__(self, ui) -> None:
        self.ui = ui
        self.run_id: str | None = None
        self.task: Task | None = None
        self.done = threading.Event()

    def accepts(self, run_id: str | None) -> bool:
        # Events can arrive before run.start has returned the id; the server runs one task at a time.
        return self.run_id is None or run_id == self.run_id

    def finish(self, task: Task) -> None:
        if not self.done.is_set():
            self.task = task
            self.done.set()


def remote_run(link: ServerLink, objective: str, ui, *, cancel: threading.Event | None = None,
               spoken: bool = False, selected_text: str | None = None, source: str = "cli",
               previous: str | None = None, model: str | None = None, max_steps: int | None = None) -> Task:
    """Runs `objective` on the server, showing it on `ui`. Blocks until the run ends."""
    cancel = cancel or threading.Event()
    current = getattr(link, "active_run", None)
    if current is not None and not current.done.is_set():   # e.g. a Slack run while a voice run goes on
        return _failed(objective, "Rigsby is already working on something from this laptop.")
    run = RemoteRun(ui)
    link.active_run = run
    try:
        try:
            started = link.request("run.start", {
                "objective": objective, "spoken": spoken, "selected_text": selected_text, "source": source,
                "previous": previous, "model": model, "max_steps": max_steps,
                "user_name": getattr(getattr(link, "settings", None), "user_name", "") or ""})
        except RemoteError as e:
            return _failed(objective, e.message)
        except ServerUnavailable as e:
            return _failed(objective, str(e))
        run.run_id = started["run_id"]
        cancel_sent = False
        next_poll = time.monotonic() + STATUS_POLL_SECONDS
        while not run.done.wait(0.25):
            if cancel.is_set() and not cancel_sent:
                try:
                    link.request("run.cancel", {"run_id": run.run_id}, timeout=10)
                    cancel_sent = True
                except (ServerUnavailable, RemoteError):
                    pass
            if time.monotonic() >= next_poll:
                next_poll = time.monotonic() + STATUS_POLL_SECONDS
                if not link.connected:
                    if not link.auto_reconnect:
                        return _failed(objective, "Lost the connection to the Rigsby server; the run may "
                                                  "still be going there (see the portal or `rigsby status`).")
                    continue
                # Catch a run.finished missed while disconnected.
                try:
                    status = link.request("run.status", {"run_id": run.run_id}, timeout=10)
                    if status.get("state") == "finished" and status.get("task"):
                        run.finish(Task.from_json(status["task"]))
                except (ServerUnavailable, RemoteError):
                    pass
        return run.task  # type: ignore[return-value]
    finally:
        if link.active_run is run:
            link.active_run = None


def _failed(objective: str, message: str) -> Task:
    task = Task(objective=objective, max_steps=0)
    task.finish(TaskStatus.FAILED, message)
    return task


class RemotePhoneConnection:
    """A `Connection` to the phone through the server."""

    def __init__(self, link: ServerLink):
        self.link = link

    def call(self, path: str, payload: dict[str, Any] | None = None, *, binary: bool = False,
             retries: int = 0, timeout: float | None = None) -> Any:
        try:
            result = self.link.request("phone.call", {"path": path, "payload": payload or {}, "binary": binary,
                                                      "retries": retries, "timeout": timeout},
                                       timeout=(timeout or 20.0) * (retries + 1) + 15.0)
        except RemoteError as e:
            if e.kind == "command":
                raise CommandError(e.code or "unknown", e.message) from e
            if e.kind == "unreachable":
                raise OperatorUnreachable(e.message) from e
            if e.kind == "auth":
                raise OperatorAuthError(e.message) from e
            raise OperatorError(e.message) from e
        if binary:
            return result["meta"], crypto.unb64(result["data_b64"])
        return result["data"]

    def health(self) -> dict[str, Any]:
        return self.link.request("status")["phone"]

    def close(self) -> None:
        pass
