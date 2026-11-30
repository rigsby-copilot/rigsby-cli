"""Claude Code sessions started directly on this laptop (VS Code, the terminal, the desktop app, `claude -p`),
so the job list shows all Claude Code work, whoever started it.

Claude Code writes every session to <claude dir>/projects/<folder>/<session id>.jsonl. `ClaudeSessions`
follows those files (read only; nothing in Claude Code is configured) and makes one entry per session:
"running" while Claude works on a prompt, "done" once it has answered, "running" again at the next prompt.
Subagents, and sessions nobody typed a prompt in, are left out.

Jobs Rigsby starts are in the list already. They run under a session id that begins with `RIGSBY_PREFIX`
(`new_session_id`), so they are recognised here; older ones are recognised by the session id in their logs.

What leaves this laptop (`shared`): the title (or the start of the first prompt), folder, status and times.
Prompts in full, progress and Claude's answers are only shown in this laptop's own portal (`local`).
RIGSBY_CLAUDE_SESSIONS=0 turns all of this off. Rigsby never stops these sessions.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from rigsby_core.models.job import DONE, FAILED, INTERRUPTED, MAX_PROGRESS, RUNNING, tail

DIRECT = "direct"             # an entry's "origin"
RIGSBY_PREFIX = "52494753-"   # "RIGS": session ids of jobs Rigsby started
MAX_SESSIONS = 100
MAX_LOCAL_PROMPT, MAX_LOCAL_RESULT = 4000, 4000
MAX_SHARED_PROMPT = 200
POLL = 3.0
IDLE_GRACE = 10.0             # Claude says it's idle, and its last line is this old
DEAD_GRACE = 15 * 60.0        # no process for the session, and its last line is this old
STUCK = 4 * 3600.0            # no new line for this long: not running, whatever the process list says

APPS = {"claude-vscode": "VS Code", "cli": "terminal", "claude-desktop": "desktop app", "sdk-cli": "claude -p"}
_SESSION_FILE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
# Context the apps add around what the user typed.
_ADDED = re.compile(r"<(system-reminder|ide_[a-z_]+|local-command-[a-z]+)\b[^>]*>.*?</\1>", re.S)
_PASTE_TAG = re.compile(r"</?pasted_content\b[^>]*>")
_COMMAND = re.compile(r"<command-name>\s*(.*?)\s*</command-name>", re.S)
_COMMAND_ARGS = re.compile(r"<command-args>\s*(.*?)\s*</command-args>", re.S)
_INTERRUPTED = "[Request interrupted by user"


def enabled() -> bool:
    return os.environ.get("RIGSBY_CLAUDE_SESSIONS", "1").strip().lower() not in ("0", "false", "no", "off")


def claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def new_session_id() -> str:
    """A session id for a job Rigsby starts: a valid UUID, recognisable later without keeping a list."""
    return RIGSBY_PREFIX + str(uuid.uuid4()).split("-", 1)[1]


def job_sessions(jobs_directory: Path) -> set[str]:
    """The sessions of jobs Rigsby ran before their ids were recognisable, from the start of each job's log."""
    found: set[str] = set()
    for log in jobs_directory.glob("*.log"):
        try:
            with open(log, encoding="utf-8", errors="replace") as f:
                match = re.search(r'"session_id"\s*:\s*"([0-9a-f-]{36})"', f.read(65536))
        except OSError:
            continue
        if match:
            found.add(match.group(1))
    return found


def _when(text: Any) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Session:
    """One transcript, read as it grows."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.id = session_id.replace("-", "")[:12]
        self.offset = 0
        self.title = self.prompt = self.last_prompt = self.folder = self.app = ""
        self.prompts = 0
        self.created_at = self.started_at = self.finished_at = self.last_at = 0.0
        self.state = ""   # as far as the transcript says; "" until the first prompt
        self.progress = self.result = self.error = ""
        self._command = ""

    def feed(self, record: dict[str, Any]) -> None:
        kind = record.get("type")
        if kind == "ai-title":
            self.title = str(record.get("aiTitle") or self.title)
            return
        if kind not in ("user", "assistant") or record.get("isSidechain"):
            return
        at = _when(record.get("timestamp"))
        self.last_at = max(self.last_at, at)
        self.folder = self.folder or str(record.get("cwd") or "")
        self.app = self.app or str(record.get("entrypoint") or "")
        message = record.get("message")
        if isinstance(message, dict):
            (self._user if kind == "user" else self._assistant)(record, message.get("content"), message, at)

    def _user(self, record: dict[str, Any], content: Any, message: dict[str, Any], at: float) -> None:
        if record.get("isMeta") or record.get("isCompactSummary"):
            return
        if isinstance(content, str):
            text = content
        else:
            blocks = [b for b in content or [] if isinstance(b, dict)]
            if any(b.get("type") == "tool_result" for b in blocks):
                return
            text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
            if not text.strip() and blocks:
                text = "(an image)"
        if text.lstrip().startswith(_INTERRUPTED):
            if self.state == RUNNING:
                self.state, self.finished_at = INTERRUPTED, at
            return
        origin = record.get("origin")
        if record.get("promptSource") == "system" or (isinstance(origin, dict) and origin.get("kind") != "human"):
            if self.prompts:
                self._working(at)   # e.g. a background task reporting back: Claude goes on
            return
        if command := _COMMAND.search(text):
            args = _COMMAND_ARGS.search(text)
            # Only a prompt if Claude answers: /cost and the like don't reach it.
            self._command = f"/{command.group(1).lstrip('/')} {args.group(1) if args else ''}".strip()
            return
        text = _PASTE_TAG.sub("", _ADDED.sub("", text)).strip()
        if text and not text.startswith(("<bash-", "<task-notification>")):
            self._prompted(text, at)

    def _prompted(self, text: str, at: float) -> None:
        self.prompts += 1
        self.last_prompt = text[:MAX_LOCAL_PROMPT]
        self.prompt = self.prompt or self.last_prompt
        self.created_at = self.created_at or at
        self._command = self.result = ""
        self._working(at)

    def _working(self, at: float) -> None:
        if self.state != RUNNING:
            self.started_at = at
        self.state, self.finished_at, self.progress, self.error = RUNNING, 0.0, "", ""

    def _assistant(self, record: dict[str, Any], content: Any, message: dict[str, Any], at: float) -> None:
        if message.get("model") == "<synthetic>" and not record.get("isApiErrorMessage"):
            return
        if self._command:
            self._prompted(self._command, at)
        if not self.prompts:
            return
        blocks = [b for b in content or [] if isinstance(b, dict)] if not isinstance(content, str) else \
            [{"type": "text", "text": content}]
        text = "\n\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text").strip()
        if record.get("isApiErrorMessage"):
            self.state, self.finished_at, self.error = FAILED, at, _line(text, MAX_PROGRESS)
            return
        if text:
            self.result = tail(text, MAX_LOCAL_RESULT)
        if message.get("stop_reason") in (None, "tool_use", "pause_turn"):
            if self.state != RUNNING:
                self._working(at)
            from rigsby_client.jobs import _progress

            self.progress = _progress({"type": "assistant", "message": {"content": blocks}}) or self.progress
        else:
            self.state, self.finished_at, self.progress = DONE, at, ""

    def status(self, live: dict[str, str], now: float) -> tuple[str, float]:
        """(status, finished_at). A transcript just stops when Claude is closed mid-answer, so "running" is
        checked against Claude Code's own list of sessions (`live`: session id -> idle or busy)."""
        if self.state != RUNNING:
            return self.state, self.finished_at
        quiet = now - self.last_at
        state = live.get(self.session_id)
        if quiet > STUCK or (state is None and quiet > DEAD_GRACE):
            return INTERRUPTED, self.last_at
        if state == "idle" and quiet > IDLE_GRACE:
            return INTERRUPTED, self.last_at
        return RUNNING, 0.0

    def local(self, live: dict[str, str], now: float) -> dict[str, Any]:
        status, finished_at = self.status(live, now)
        app = APPS.get(self.app)
        return {"id": self.id, "origin": DIRECT, "session_id": self.session_id, "title": self.title,
                "prompt": self.prompt, "last_prompt": self.last_prompt if self.prompts > 1 else "",
                "prompts": self.prompts, "folder": self.folder, "run_at": 0.0, "created_at": self.created_at,
                "created_by": "Claude Code" + (f" · {app}" if app else ""), "status": status,
                "started_at": self.started_at, "finished_at": finished_at,
                "progress": self.progress if status == RUNNING else "", "result": self.result, "error": self.error,
                "cost_usd": 0.0, "turns": 0, "updated_at": max(self.last_at, finished_at)}


def shared(entry: dict[str, Any]) -> dict[str, Any]:
    """What other devices get of an entry: which session it is and how it stands, not what was said in it."""
    return {**entry, "prompt": _line(entry["title"] or entry["prompt"], MAX_SHARED_PROMPT), "last_prompt": "",
            "progress": "", "result": "", "error": ""}


class ClaudeSessions:
    def __init__(self, directory: Path | None = None, ignore: set[str] | None = None):
        self.directory = directory or claude_dir()
        self._ignore = ignore or set()
        self._lock = threading.Lock()
        self._sessions: dict[Path, Session] = {}
        self._seen: dict[str, tuple] = {}
        self._stop = threading.Event()
        self.on_change: Callable[[], None] | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="rigsby-claude-sessions", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.poll() and self.on_change is not None:
                    self.on_change()
            except Exception as e:  # noqa: BLE001 - another version's files must not stop the watcher
                print(f"! Reading Claude Code's sessions failed: {type(e).__name__}: {e}", flush=True)
                self._stop.wait(60)
            self._stop.wait(POLL)

    def _files(self) -> list[tuple[Path, int]]:
        found = []
        for path in (self.directory / "projects").glob("*/*.jsonl"):
            name = path.stem
            if not _SESSION_FILE.match(name) or name.startswith(RIGSBY_PREFIX) or name in self._ignore:
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            found.append((info.st_mtime, path, info.st_size))
        found.sort(key=lambda f: f[0], reverse=True)
        return [(path, size) for _, path, size in found[:MAX_SESSIONS]]

    def poll(self) -> bool:
        """Read what is new. True if an entry appeared, went away, or changed its status, title or prompts."""
        files = self._files()
        with self._lock:
            sessions = {path: self._sessions.get(path) or Session(path.stem) for path, _ in files}
        for path, size in files:
            session = sessions[path]
            if size < session.offset:  # rewritten
                session = sessions[path] = Session(path.stem)
            if size > session.offset:
                try:
                    with self._lock:
                        self._read(path, session)
                except OSError:
                    continue
        with self._lock:
            self._sessions = sessions
        seen = {e["id"]: (e["status"], e["title"], e["prompts"]) for e in self.entries()}
        changed, self._seen = seen != self._seen, seen
        return changed

    @staticmethod
    def _read(path: Path, session: Session) -> None:
        with open(path, "rb") as f:
            f.seek(session.offset)
            for raw in f:
                if not raw.endswith(b"\n"):
                    break  # still being written
                session.offset += len(raw)
                if b'"user"' not in raw and b'"assistant"' not in raw and b'"ai-title"' not in raw:
                    continue
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    session.feed(record)

    def _live(self) -> dict[str, str]:
        from rigsby_client.daemon import _alive

        live: dict[str, str] = {}
        for path in (self.directory / "sessions").glob("*.json"):
            try:
                data = json.loads(path.read_text())
                if _alive(int(data["pid"])):
                    live[str(data["sessionId"])] = str(data.get("status") or "")
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return live

    def entries(self) -> list[dict[str, Any]]:
        """Every session, in full: for this laptop's own portal."""
        live, now = self._live(), time.time()
        with self._lock:
            return [s.local(live, now) for s in self._sessions.values() if s.prompts]

    def shared(self) -> list[dict[str, Any]]:
        return [shared(e) for e in self.entries()]

    def find(self, entry_id: str) -> bool:
        with self._lock:
            return any(len(entry_id) >= 3 and s.id.startswith(entry_id) for s in self._sessions.values() if s.prompts)
