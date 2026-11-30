"""`rigsby start | stop | status`: Rigsby running in the background on this laptop.

`rigsby start` launches `rigsby start --foreground` as a detached process (its own session, output to
config_dir()/daemon/rigsby.log) and returns. That process keeps the connection to the server, answers
memory syncs, serves the portal and, with the voice extras, listens for push-to-talk (macOS: hold Fn,
voice/listener.py; Windows and Linux: hold Right Ctrl, voice/desktop.py). It
describes itself in config_dir()/daemon/state.json (`Heartbeat`), which `rigsby status` reads; a state
file whose process is gone is stale and ignored. `rigsby stop` sends SIGTERM (SIGKILL after a wait).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from rigsby_core import config

START_WAIT_S = 20.0
STOP_WAIT_S = 10.0


def daemon_dir() -> Path:
    return config.config_dir() / "daemon"


def state_path() -> Path:
    return daemon_dir() / "state.json"


def log_path() -> Path:
    return daemon_dir() / "rigsby.log"


def _alive(pid: int) -> bool:
    if sys.platform == "win32":  # os.kill(pid, 0) would end the process there
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running() -> dict[str, Any] | None:
    """The background process's state, or None when it isn't running."""
    try:
        state = json.loads(state_path().read_text())
        pid = int(state["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return state if _alive(pid) else None


class Heartbeat:
    """Written by the background process; what `rigsby status` shows."""

    def __init__(self, mode: str, args: list[str]):
        self._lock = threading.Lock()
        self.data: dict[str, Any] = {"pid": os.getpid(), "started_at": time.time(), "mode": mode, "args": args,
                                     "connected": False, "message": "Starting", "portal": None}
        self._write()

    def update(self, **values: Any) -> None:
        with self._lock:
            self.data.update(values, updated_at=time.time())
            self._write()

    def _write(self) -> None:
        path = state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(path)

    def close(self) -> None:
        try:
            if json.loads(state_path().read_text()).get("pid") == os.getpid():
                state_path().unlink()
        except (OSError, ValueError):
            pass


def _detached() -> dict:
    """Popen options that keep the background process running after this terminal closes."""
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        return {"creationflags": flags}
    return {"start_new_session": True}


def spawn(args: list[str]) -> tuple[int | None, str]:
    """Starts the background process with these `rigsby start` options; (pid, message)."""
    daemon_dir().mkdir(parents=True, exist_ok=True)
    with open(log_path(), "ab") as log:
        log.write(f"\n=== rigsby start {' '.join(args)} at {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n".encode())
        log.flush()
        proc = subprocess.Popen([sys.executable, "-m", "rigsby_client", "start", "--foreground", *args],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8:replace"}, **_detached())
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return None, f"Rigsby stopped right away (exit {proc.returncode}):\n{tail_log()}"
        state = running()
        if state and state.get("pid") == proc.pid:
            return proc.pid, state.get("message") or "Started"
        time.sleep(0.2)
    return proc.pid, "Still starting"


def stop() -> bool:
    """Stops the background process; False if it wasn't running."""
    state = running()
    if state is None:
        return False
    pid = int(state["pid"])
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_WAIT_S
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if _alive(pid):
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # Windows has no SIGKILL; SIGTERM ends it there
        time.sleep(0.2)
    state_path().unlink(missing_ok=True)
    return True


def tail_log(lines: int = 15) -> str:
    try:
        return "\n".join(log_path().read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def run_headless(heartbeat: Heartbeat, portal_port: int | None) -> int:
    """The background process without voice (--no-voice, or the voice extras aren't installed):
    the server connection, memory sync and the portal."""
    import webbrowser

    from rigsby_client.portal.server import PortalServer, RemoteBackend
    from rigsby_client.server_link import ServerLink, load_settings

    settings = load_settings()
    if settings is None:
        print("This laptop is not set up yet. Run: rigsby setup")
        return 1
    link = ServerLink(settings)
    from rigsby_client.run_history import RunHistory

    link.run_history = RunHistory()  # this laptop keeps the run history; the server relays it

    def on_state(connected: bool, message: str) -> None:
        print(("· " if connected else "! ") + message, flush=True)
        heartbeat.update(connected=connected, message=message)

    link.on_state = on_state
    server = None
    if portal_port is not None:
        try:
            server = PortalServer(None, port=portal_port, backend=RemoteBackend(link))
            server.start()
            heartbeat.update(portal=server.url)
            print(f"Portal: {server.url}", flush=True)

            def open_resolver(url=f"{server.url}/#/memory") -> None:
                print(f"! Your devices changed the same notes differently. Resolve it: {url}", flush=True)
                webbrowser.open(url)

            link.on_memory_conflict = open_resolver
        except OSError as e:
            print(f"Portal not started (port {portal_port}: {e}).", flush=True)
    from rigsby_client import jobs, rooms, slack_agent

    laptop_jobs = jobs.attach(link)
    rooms.attach(link, open_url=(lambda room_id: webbrowser.open(f"{server.url}/#/rooms/{room_id}"))
                 if server is not None else None)
    slack = slack_agent.attach(link)
    link.keep_connected()
    heartbeat.update(message="Connecting")

    done = threading.Event()
    link.on_signed_out = done.set   # signed out by the server: stop (the data stays here)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    while not done.wait(1.0):
        pass
    laptop_jobs.stop()
    slack.stop()
    link.close()
    if server is not None:
        server.stop()
    return 0
