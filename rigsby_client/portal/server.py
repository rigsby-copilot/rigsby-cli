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
    POST /api/presence         {"focused"}: the portal tab is focused (hides the overlay)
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
    """Run history from the Rigsby server (it lives where the agent runs); the memory from this laptop's
    repo (memory_repo.py), shared with the other devices through the server after every change."""

    def __init__(self, link, repo_factory=None):
        from rigsby_client.memory_sync import open_repo

        self.link = link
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
        return self.link.request("runs.list", {"limit": MAX_RUNS})

    def read_run(self, run_id: str) -> dict[str, Any] | None:
        return self.link.request("runs.get", {"id": run_id})

    def screenshot(self, run_id: str, name: str) -> bytes | None:
        from rigsby_core import crypto

        found = self.link.request("runs.screenshot", {"id": run_id, "name": name})
        return crypto.unb64(found["data_b64"]) if found else None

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

    def jobs(self) -> dict[str, Any]:
        """Claude Code jobs on every laptop of the profile that is online; the server gathers them live."""
        return self.link.request("jobs.list", {}, timeout=60)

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
