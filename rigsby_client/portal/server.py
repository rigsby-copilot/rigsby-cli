"""The portal's local web server: the React app plus a small JSON API.

Listens on 127.0.0.1 only. Requests must name the portal's own host (stops DNS rebinding),
and anything that changes state must come from the portal's own origin with a JSON body
(stops other websites from driving Rigsby through your browser).

    GET  /api/state            live state (see Hub); {"live": false} without the background process
    GET  /api/events           the same, as Server-Sent Events on every change
    GET  /api/runs             run history, newest first
    GET  /api/runs/<id>        one run's task.json plus its screenshot names
    GET  /api/runs/<id>/<png>  a screenshot
    GET  /api/memory           {"text", "path", "conflict"}   (this laptop's memory repo)
    PUT  /api/memory           {"text", "base"?}: 409 if the memory no longer matches base
    GET  /api/memory/conflict  {"ours", "theirs", "base", "merged"} when a sync needs the user
    GET  /api/jobs             {"jobs", "laptops"}: Claude Code jobs on all your laptops online (from the server)
    POST /api/jobs/<id>/cancel cancel one (on whichever laptop holds it)
    POST /api/memory/resolve   {"text"}: commit the resolution as a merge of both histories
    GET  /api/rooms            {"current", "previous"}: this profile's rooms (rooms.py), with members and notes
    POST /api/rooms            {"action": "create"|"join", "room", "passkey", "hours"?, "responsibilities"?}
    POST /api/rooms/<id>/leave
    PUT  /api/rooms/<id>/collaboration  {"text", "base"}: 409 if it changed since base
    PUT  /api/rooms/<id>/me    {"responsibilities"}
    POST /api/rooms/<id>/messages {"text", "to"?: [name or email], "kind"?: "request"}: a message to the room
                               (default: everyone); a request asks one member's Rigsby to do something
    GET  /api/rooms/requests   {"incoming", "outgoing"}: requests for you and yours, with their status
    POST /api/rooms/requests/<request id>/reply {"status": accepted|declined|done|failed, "text"?}
    GET  /api/rooms/<id>/conflict, POST /api/rooms/<id>/resolve {"text"}: collaboration.md changed on two devices
    POST /api/presence         {"focused"}: the portal tab is focused (shown in the state)
    POST /api/buttons/<id>     press a button on the current panel
    POST /api/run              {"objective"}: start a run
    POST /api/answer           {"text"}: answer Rigsby's question
    POST /api/stop             stop the current run
"""

from __future__ import annotations

import json
import mimetypes
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from rigsby_core.channel import RemoteError
from rigsby_core.connection import OperatorError
from rigsby_client.memory_repo import MemoryConflict, MemoryRepoError
from rigsby_client.portal.hub import Hub

DEFAULT_PORT = 8766
STATIC_DIR = Path(__file__).parent / "static"
# Run ids and screenshot names as the server's run logs use them (server/rigsby_server/history.py).
RUN_ID = re.compile(r"^\d{8}-\d{6}$")
ROOM = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
JOB_ID = re.compile(r"^[0-9a-f]{3,32}$")
SHOT = re.compile(r"^step_\d{2,}\.png$")
MAX_BODY = 256 * 1024
MAX_RUNS = 300

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>Rigsby</title>
<body style="font:15px system-ui;margin:40px;max-width:560px">
<h2>The Rigsby portal isn't built yet</h2>
<p>From the repository root:</p><pre>cd client/web
npm install
npm run build</pre><p>then reload this page. The API is already running.</p></body>"""




class RemoteBackend:
    """Run history and the memory from this laptop (run_history.py, memory_repo.py); the server only relays
    them between the devices."""

    def __init__(self, link, repo_factory=None, history=None):
        from rigsby_client.memory_sync import open_repo
        from rigsby_client.run_history import RunHistory

        self.link = link
        self.history = history or getattr(link, "run_history", None) or RunHistory()
        def default_repo():
            from rigsby_client.server_link import load_settings

            settings = getattr(link, "settings", None) or load_settings()
            return open_repo(settings.email if settings else "")

        self.repo_factory = repo_factory or default_repo

    def _synced(self) -> None:
        from rigsby_client.memory_sync import announce

        if self.link is not None:
            threading.Thread(target=announce, args=(self.link,), daemon=True, name="rigsby-memory-sync").start()

    def list_runs(self) -> list[dict[str, Any]]:
        return self.history.list_runs(MAX_RUNS)

    def read_run(self, run_id: str) -> dict[str, Any] | None:
        return self.history.read_run(run_id)

    def screenshot(self, run_id: str, name: str) -> bytes | None:
        return self.history.screenshot(run_id, name)

    def memory(self) -> dict[str, Any]:
        repo = self.repo_factory()
        return {"text": repo.read(), "path": str(repo.path / "memory.md"), "conflict": repo.pending_conflict() is not None}

    def write_memory(self, text: str, base: str | None) -> dict[str, Any]:
        self.repo_factory().save(text, base)
        self._synced()
        return self.memory()

    def memory_conflict(self) -> dict[str, Any] | None:
        c = self.repo_factory().conflict()
        return None if c is None else {"ours": c.ours, "theirs": c.theirs, "base": c.base, "merged": c.merged}

    def resolve_memory(self, text: str) -> dict[str, Any]:
        self.repo_factory().resolve(text)
        self._synced()
        return self.memory()

    # Rooms (rooms.py): only while Rigsby runs here (`rigsby start`), which takes part in them.

    def _rooms(self):
        rooms = getattr(self.link, "rooms", None)
        if rooms is None:
            raise RemoteError("unavailable", "Rooms need Rigsby running on this laptop (rigsby start)")
        return rooms

    def rooms(self) -> dict[str, Any]:
        return self._rooms().listing()

    def room_action(self, body: dict[str, Any]) -> dict[str, Any]:
        rooms, action = self._rooms(), body.get("action")
        room, passkey = str(body.get("room") or ""), str(body.get("passkey") or "")
        responsibilities = str(body.get("responsibilities") or "")
        if action == "create":
            return rooms.create(room, passkey, hours=float(body.get("hours") or 0), responsibilities=responsibilities)
        if action == "join":
            return rooms.join(room, passkey, responsibilities=responsibilities)
        raise ValueError("action must be create or join")

    def leave_room(self, room: str) -> dict[str, Any]:
        self._rooms().leave(room)
        return self.rooms()

    def save_collaboration(self, room: str, text: str, base: str | None) -> dict[str, Any]:
        return self._rooms().save_collaboration(room, text, base)

    def set_responsibilities(self, room: str, text: str) -> dict[str, Any]:
        return self._rooms().set_responsibilities(room, text)

    def send_message(self, room: str, text: str, to: list[str], kind: str = "message") -> dict[str, Any]:
        if kind == "request":
            return self._rooms().ask(room, ",".join(to), text)
        return self._rooms().send(room, text, to)

    def room_requests(self) -> dict[str, Any]:
        return self._rooms().requests()

    def reply_request(self, request_id: str, status: str, text: str) -> dict[str, Any]:
        return self._rooms().reply(request_id, status, text)

    def room_conflict(self, room: str) -> dict[str, Any] | None:
        c = self._rooms().conflict(room)
        return None if c is None else {"ours": c.ours, "theirs": c.theirs, "base": c.base, "merged": c.merged}

    def resolve_room(self, room: str, text: str) -> dict[str, Any]:
        return self._rooms().resolve(room, text)

    def jobs(self) -> dict[str, Any]:
        """Claude Code jobs on every laptop of the profile that is online; the server gathers them live."""
        listing = self.link.request("jobs.list", {}, timeout=60)
        jobs = getattr(self.link, "jobs", None)
        if jobs is None:
            return listing
        # Sessions you started yourself on this laptop: in full here, though the server only gets their outline.
        mine = {e["id"]: e for e in jobs.sessions.entries()} if jobs.sessions is not None else {}
        merged = []
        for job in listing.get("jobs") or []:
            if job.get("laptop") != self.link.settings.key_id:
                jobs.remember(job)  # sessions on other laptops aren't announced as they change: keep this copy
            elif job.get("origin") == "direct" and job.get("id") in mine:
                job = {**job, **mine[job["id"]]}
            merged.append(job)
        return {**listing, "jobs": merged}

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        return self.link.request("jobs.cancel", {"id": job_id}, timeout=60)


class PortalServer:
    def __init__(self, hub: Hub | None, backend: RemoteBackend, port: int = DEFAULT_PORT, host: str = "127.0.0.1"):
        self.hub = hub
        self.backend = backend
        self.httpd = ThreadingHTTPServer((host, port), _make_handler(self))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        self._stopping = threading.Event()

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}"

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="rigsby-portal", daemon=True).start()

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def stop(self) -> None:
        self._stopping.set()
        self.httpd.shutdown()


def _make_handler(server: PortalServer):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "Rigsby"

        def log_message(self, format, *args):  # noqa: A002 - quiet; the terminal is for Rigsby
            pass

        # Guards ---------------------------------------------------------------------

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in server.allowed_hosts

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            # Browsers always send Origin on cross-site writes; tools like curl don't send one.
            return origin is None or origin in server.allowed_origins

        def _json_body(self) -> dict[str, Any] | None:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return None
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return None
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return None
            return body if isinstance(body, dict) else None

        # Responses ------------------------------------------------------------------

        def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}
            headers.update(extra or {})
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data).encode(), "application/json")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        def _state(self) -> dict[str, Any]:
            if server.hub is None:
                return {"live": False}
            return server.hub.snapshot()[1]

        # Routing --------------------------------------------------------------------

        def do_GET(self) -> None:  # noqa: N802
            try:
                self._get()
            except (OperatorError, RemoteError) as e:  # the laptop's portal cannot reach the Rigsby server
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
            except ValueError as e:   # e.g. a room this profile isn't in
                self._error(HTTPStatus.BAD_REQUEST, str(e))

        def _get(self) -> None:
            if not self._host_ok():
                return self._error(HTTPStatus.FORBIDDEN, "bad host")
            path = unquote(urlparse(self.path).path)
            parts = [p for p in path.split("/") if p]
            if parts[:1] != ["api"]:
                return self._static(path)
            match parts[1:]:
                case ["state"]:
                    return self._json(self._state())
                case ["events"]:
                    return self._events()
                case ["runs"]:
                    return self._json(server.backend.list_runs())
                case ["runs", run_id]:
                    run = server.backend.read_run(run_id)
                    return self._json(run) if run else self._error(404, "no such run")
                case ["runs", run_id, name] if RUN_ID.match(run_id) and SHOT.match(name):
                    data = server.backend.screenshot(run_id, name)
                    if data is None:
                        return self._error(404, "no such screenshot")
                    return self._send(200, data, "image/png", {"Cache-Control": "max-age=86400"})
                case ["memory"]:
                    return self._json(server.backend.memory())
                case ["memory", "conflict"]:
                    conflict = server.backend.memory_conflict()
                    return self._json(conflict) if conflict else self._error(404, "no memory conflict")
                case ["jobs"]:
                    return self._json(server.backend.jobs())
                case ["rooms"]:
                    return self._json(server.backend.rooms())
                case ["rooms", "requests"]:
                    return self._json(server.backend.room_requests())
                case ["rooms", room, "conflict"] if ROOM.match(room):
                    conflict = server.backend.room_conflict(room)
                    return self._json(conflict) if conflict else self._error(404, "no conflict in that room")
            return self._error(404, "not found")

        do_HEAD = do_GET

        def do_PUT(self) -> None:  # noqa: N802
            self._write("PUT")

        def do_POST(self) -> None:  # noqa: N802
            self._write("POST")

        def _write(self, method: str) -> None:
            try:
                self._write_checked(method)
            except (OperatorError, RemoteError) as e:
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
            except MemoryRepoError as e:
                self._error(HTTPStatus.CONFLICT, str(e))
            except ValueError as e:   # a room action the user can fix (wrong passkey, bad room ID, ...)
                self._error(HTTPStatus.BAD_REQUEST, str(e))

        def _write_checked(self, method: str) -> None:
            if not self._host_ok() or not self._origin_ok():
                return self._error(HTTPStatus.FORBIDDEN, "not allowed from this origin")
            body = self._json_body()
            if body is None:
                return self._error(HTTPStatus.BAD_REQUEST, "expected a JSON object body")
            parts = [p for p in unquote(urlparse(self.path).path).split("/") if p]
            if method == "PUT" and parts == ["api", "memory"]:
                text, base = body.get("text"), body.get("base")
                if not isinstance(text, str):
                    return self._error(400, "text must be a string")
                # `base` is the text the editor started from: don't overwrite a note added meanwhile
                # (e.g. "remember …" by voice).
                try:
                    return self._json(server.backend.write_memory(text, base if isinstance(base, str) else None))
                except MemoryConflict as e:
                    return self._json({"error": str(e), **server.backend.memory()}, 409)
            if method == "POST" and parts == ["api", "memory", "resolve"]:
                text = body.get("text")
                if not isinstance(text, str):
                    return self._error(400, "text must be a string")
                return self._json(server.backend.resolve_memory(text))
            if parts[:2] == ["api", "rooms"]:
                return self._room_write(method, parts[2:], body)
            if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel" \
                    and JOB_ID.match(parts[2]):
                return self._json(server.backend.cancel_job(parts[2]))
            if method != "POST" or parts[:1] != ["api"]:
                return self._error(404, "not found")
            hub = server.hub
            if hub is None:
                return self._error(HTTPStatus.SERVICE_UNAVAILABLE, "Rigsby is not running (rigsby start)")
            match parts[1:]:
                case ["presence"]:
                    hub.presence(bool(body.get("focused")))
                    return self._json({"ok": True})
                case ["buttons", button_id]:
                    if not hub.press(button_id):
                        return self._error(409, "that button is no longer shown")
                    return self._json({"ok": True})
                case ["run"]:
                    objective = str(body.get("objective") or "").strip()
                    if not objective:
                        return self._error(400, "objective is empty")
                    if hub.controller is None:
                        return self._error(503, "not ready")
                    if err := hub.controller.start(objective):
                        return self._error(409, err)
                    return self._json({"ok": True})
                case ["answer"]:
                    if hub.controller is None or not hub.controller.answer(str(body.get("text") or "")):
                        return self._error(409, "Rigsby isn't waiting for an answer")
                    return self._json({"ok": True})
                case ["stop"]:
                    if hub.controller is None or not hub.controller.stop():
                        return self._error(409, "nothing is running")
                    return self._json({"ok": True})
            return self._error(404, "not found")

        def _room_write(self, method: str, rest: list[str], body: dict[str, Any]) -> None:
            backend = server.backend
            if method == "POST" and rest == []:
                return self._json(backend.room_action(body))
            if method == "POST" and len(rest) == 3 and rest[0] == "requests" and rest[2] == "reply":
                if not re.match(r"^[0-9a-f]{4,32}$", rest[1]):
                    return self._error(404, "not found")
                return self._json(backend.reply_request(rest[1], str(body.get("status") or ""),
                                                        str(body.get("text") or "")))
            if len(rest) != 2 or not ROOM.match(rest[0]):
                return self._error(404, "not found")
            room, what = rest
            text = body.get("text")
            if method == "POST" and what == "leave":
                return self._json(backend.leave_room(room))
            if method == "PUT" and what == "me":
                return self._json(backend.set_responsibilities(room, str(body.get("responsibilities") or "")))
            if not isinstance(text, str):
                return self._error(400, "text must be a string")
            if method == "POST" and what == "messages":
                to = body.get("to") or []
                if not isinstance(to, list) or not all(isinstance(t, str) for t in to):
                    return self._error(400, "to must be a list of names or emails")
                return self._json(backend.send_message(room, text, to, "request" if body.get("kind") == "request" else "message"))
            if method == "PUT" and what == "collaboration":
                base = body.get("base")
                try:
                    return self._json(backend.save_collaboration(room, text, base if isinstance(base, str) else None))
                except MemoryConflict as e:
                    return self._json({"error": str(e)}, 409)
            if method == "POST" and what == "resolve":
                return self._json(backend.resolve_room(room, text))
            return self._error(404, "not found")

        # Server-Sent Events -----------------------------------------------------------

        def _events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.close_connection = True
            try:
                if server.hub is None:
                    self._event(self._state())
                    while not server._stopping.wait(15):
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                    return
                version, state = server.hub.snapshot()
                self._event(state)
                while not server._stopping.is_set():
                    new_version, state = server.hub.wait(version, timeout=15)
                    if new_version == version:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    version = new_version
                    self._event(state)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def _event(self, data: Any) -> None:
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
            self.wfile.flush()

        # Static files (the built React app) ---------------------------------------------

        def _static(self, path: str) -> None:
            index = STATIC_DIR / "index.html"
            if not index.exists():
                return self._send(200, NOT_BUILT.encode(), "text/html; charset=utf-8")
            target = (STATIC_DIR / path.lstrip("/")).resolve()
            if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
                target = index  # client-side routes fall back to the app
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                ctype += "; charset=utf-8"
            cache = {"Cache-Control": "max-age=31536000, immutable"} if "/assets/" in path else {}
            self._send(200, target.read_bytes(), ctype, cache)

    return Handler
