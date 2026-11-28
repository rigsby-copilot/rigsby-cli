"""`rigsby`: the laptop client. The agent runs on the Rigsby server (`rigsby-server`); this
connects to it, starts runs, answers its approvals and questions, and sends phone commands through it."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import threading

from rigsby_core.apps import AppCatalog
from rigsby_core.models.decision import Decision
from rigsby_core import crypto
from rigsby_core.connection import CommandError, OperatorError
from rigsby_core.phone import Phone
from rigsby_client.server_link import (RemotePhoneConnection, ServerLink, ServerSettings, ServerUnavailable, forget_settings, load_settings, normalize_url, remote_run, save_settings)
from rigsby_core.models.task import Step, TaskStatus


class ConsoleUI:
    def info(self, message: str) -> None:
        print(f"  · {message}")

    def decision(self, step: Step, decision: Decision) -> None:
        print(f"\n[{step.index}] {decision.screen_summary}")
        print(f"    → {step.action.describe()}")
        if decision.progress:
            print(f"      {decision.progress}")

    def result(self, step: Step) -> None:
        if step.result is None:
            return
        mark = "ok" if step.result.ok else "FAILED"
        detail = f": {step.result.message}" if step.result.message else ""
        print(f"      {mark}{detail}")

    def confirm(self, action: str, reasons: list[str]) -> bool:
        print("\n  ⚠  Rigsby needs your approval")
        print(f"     Action: {action}")
        for reason in reasons:
            print(f"     Why:    {reason}")
        answer = input("     Approve? Type 'yes' to proceed: ").strip().lower()
        return answer == "yes"

    def ask(self, question: str) -> str:
        print(f"\n  ?  {question}")
        return input("     Your answer: ").strip()


def _link() -> ServerLink:
    return ServerLink.open()


def _phone() -> Phone:
    return Phone(RemotePhoneConnection(_link()))


def cmd_connect(args: argparse.Namespace) -> int:
    from rigsby_core.enroll import EnrollError
    from rigsby_client.server_link import enroll

    existing = load_settings()
    url = normalize_url(args.url or (existing.url if existing else input("Rigsby server URL: ")))
    email = args.email or input("Email: ").strip()

    def ask_code(error: str | None) -> str:
        if error:
            print(error)
        else:
            print(f"If {email} can sign in to this server, a 6-digit code is on its way (from no-reply@rigsby.rahulbaradol.in).")
        return input("Code: ")

    try:
        key = enroll(url, email, ask_code, name=args.name)
        link = ServerLink.open(ServerSettings(url, crypto.b64(key), crypto.key_id(key), 0))
        status = link.request("status")
    except EnrollError as e:
        print(f"Not signed in: {e.message}")
        return 1
    except ServerUnavailable as e:
        print(f"Could not connect: {e}")
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 130
    path = save_settings(url, key, email.strip().lower())
    print(f"Signed in to {url} as {email} (this laptop's fingerprint {crypto.key_id(key)}). Saved to {path}.")
    print(f"Phone: {_phone_line(status)}")
    return 0


def cmd_disconnect(args: argparse.Namespace) -> int:
    print("Forgot the Rigsby server." if forget_settings() else "Not connected to a Rigsby server.")
    return 0


def _phone_line(status: dict) -> str:
    phone = status.get("phone") or {}
    if not status.get("phone_paired"):
        return "not signed in (in Rigsby Operator: Sign in with email)"
    if not phone.get("connected"):
        return "paired, not connected (is the operator running on the phone, with the server URL set?)"
    return f"connected for {phone.get('connected_for_s', 0)}s (operator {phone.get('version') or '?'})"


def cmd_status(args: argparse.Namespace) -> int:
    settings = load_settings()
    if settings is None:
        print("Not connected to a Rigsby server. Run: rigsby connect <url>")
        return 1
    link = ServerLink.open(settings)
    status = link.request("status")
    print(f"Server: {settings.url} (this laptop's fingerprint {settings.key_id})")
    print(f"Phone:  {_phone_line(status)}")
    on = [name for name, enabled in (status.get("connectors") or {}).items() if enabled]
    print(f"Connectors on the server: {', '.join(on) or 'none'}")
    if status.get("run"):
        print(f"Running now: “{status['run']['objective']}”")
    if not (status.get("phone") or {}).get("connected"):
        return 0
    phone = Phone(RemotePhoneConnection(link))
    info = phone.device_info()
    print(f"Device: {info.manufacturer} {info.model}, Android {info.android_version} (API {info.sdk_int})")
    print(f"Screen: {info.width}x{info.height} @ {info.density_dpi}dpi, rotation {info.rotation}")
    print(f"Accessibility service: {'connected' if info.accessibility_connected else 'NOT connected'}")
    print(f"Screenshots: {'supported' if info.screenshot_supported else 'not supported (needs Android 11+)'}")
    try:
        lock = phone.lock_state()
    except CommandError:
        return 0
    pattern = "paused after a failed unlock" if lock.get("pattern_paused") else (
        "saved" if lock.get("pattern_saved") else "not set")
    print(f"Lock screen: {'LOCKED' if lock.get('locked') else 'unlocked'}; unlock pattern {pattern}")
    if app := lock.get("app_prompt"):
        allowed = "allowed" if lock.get("app_prompt_allowed") else "NOT on the phone's allowed list"
        print(f"Unlock prompt showing over: {app} ({allowed})")
        print(f"Recently in front (newest first): {', '.join(lock.get('recent_apps') or []) or 'none recorded'}")
    return 0


def cmd_unlock(args: argparse.Namespace) -> int:
    phone = _phone()
    state = phone.lock_state()
    if not state.get("locked"):
        print("The phone is already unlocked.")
        return 0
    if not state.get("pattern_saved"):
        print("No unlock pattern saved. Set one in the Rigsby app, or unlock the phone by hand.")
        return 1
    if state.get("pattern_paused"):
        print("Pattern unlock is paused after a failed attempt. Save the pattern again in the Rigsby app.")
        return 1
    if not ConsoleUI().confirm("unlock the phone's lock screen with your saved pattern", ["you asked to unlock"]):
        print("Not unlocked.")
        return 1
    phone.unlock()
    print("Unlocked.")
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    started = time.time()
    shot = _phone().screenshot()
    out = Path(args.output or f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}.png")
    out.write_bytes(shot.png)
    print(f"Saved {shot.width}x{shot.height} screenshot to {out} ({len(shot.png) // 1024} KB, {time.time() - started:.1f}s)")
    return 0


def cmd_tree(args: argparse.Namespace) -> int:
    tree = _phone().ui_tree()
    if args.json:
        print(json.dumps([e.__dict__ for e in tree.elements], indent=2))
        return 0
    print(f"Foreground: {tree.package}  ({len(tree.elements)} elements{', truncated' if tree.truncated else ''})")
    for e in tree.elements:
        flags = "".join(c for c, on in (("C", e.clickable), ("E", e.editable), ("S", e.scrollable)) if on)
        print(f"[{e.index:3}] {flags:3} {e.cls:20} {e.label[:60]!r:62} center={e.center}")
    return 0


def cmd_apps(args: argparse.Namespace) -> int:
    for app in _phone().list_apps():
        if not args.filter or args.filter.lower() in (app["label"] + app["package"]).lower():
            print(f"{app['label']:32} {app['package']}")
    return 0


def cmd_launch(args: argparse.Namespace) -> int:
    phone = _phone()
    package, message = AppCatalog(phone).resolve(args.app)
    if package is None:
        print(message)
        return 1
    phone.launch_app(package)
    print(f"Launched {message} ({package})")
    return 0


def cmd_input(args: argparse.Namespace) -> int:
    phone = _phone()
    match args.command:
        case "tap":
            phone.tap(args.x, args.y)
        case "swipe":
            phone.swipe(args.x1, args.y1, args.x2, args.y2, args.duration)
        case "back":
            phone.back()
        case "home":
            phone.home()
        case "type":
            phone.type_text(args.text, submit=args.submit)
    print("ok")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    objective = " ".join(args.objective).strip() or input("What should Rigsby do? ").strip()
    if not objective:
        return 1
    link = _link()
    cancel = threading.Event()
    print(f"Objective: {objective}  (Ctrl-C to stop)")
    result: list = []
    worker = threading.Thread(target=lambda: result.append(remote_run(
        link, objective, ConsoleUI(), cancel=cancel, model=args.model, max_steps=args.max_steps)), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.25)
    except KeyboardInterrupt:
        print("\nStopping after the current action…")
        cancel.set()
        worker.join(30)
    task = result[0] if result else None
    if task is None:
        print("\nThe run did not report an end.")
        return 1
    print(f"\n{task.status.value.upper()}: {task.summary}")
    return 0 if task.status == TaskStatus.COMPLETED else 1


def cmd_listen(args: argparse.Namespace) -> int:
    try:
        from rigsby_client.voice.listener import Listener
    except ImportError as e:
        print(f"Voice mode needs extra packages (macOS only): run `uv sync --extra voice`. ({e})")
        return 1
    if args.reset_position:
        from rigsby_client.voice.overlay import _position_file

        _position_file().unlink(missing_ok=True)
        print("The panel will appear at the right edge again.")
    return Listener(whisper_model=args.whisper_model, claude_model=args.model, max_steps=args.max_steps,
                    stt=args.stt, locale=args.locale, watch_browser=not args.no_watch,
                    portal_port=None if args.no_portal else args.portal_port).run()


def cmd_portal(args: argparse.Namespace) -> int:
    from rigsby_client.portal.server import PortalServer

    from rigsby_client.portal.server import RemoteBackend

    link = ServerLink.open()
    link.keep_connected()
    server = PortalServer(None, port=args.port, backend=RemoteBackend(link))
    print(f"Portal (history and memory only; start `rigsby listen` for live status): {server.url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _memory_repo():
    from rigsby_client.memory_sync import open_repo

    settings = load_settings()
    return open_repo(settings.email if settings else "")


def _sync_memory() -> None:
    """Share a local memory change with the other devices now (they also sync when they connect)."""
    from rigsby_client.memory_sync import announce

    settings = load_settings()
    if settings is None:
        return
    try:
        link = ServerLink(settings)
        link.sync_on_connect = False
        link.connect()
    except ServerUnavailable:
        print("Saved on this laptop; it syncs with your other devices when this laptop next connects.")
        return
    try:
        result = announce(link)
        if result and result.get("conflicts"):
            print("Your devices changed the same notes differently: rigsby memory resolve")
    finally:
        link.close()


def cmd_memory(args: argparse.Namespace) -> int:
    import os
    import subprocess

    from rigsby_client.memory_repo import MemoryRepoError

    try:
        repo = _memory_repo()
        match args.action:
            case "add":
                print(f"Noted: {repo.add_note(' '.join(args.text))}")
                _sync_memory()
            case "forget":
                print(f"Forgot: {repo.forget(args.number)}")
                _sync_memory()
            case "edit":
                path = repo.path / "memory.md"
                path.touch()
                code = subprocess.call([os.environ.get("EDITOR", "open"), str(path)])
                repo.commit_hand_edits()
                _sync_memory()
                return code
            case "path":
                print(repo.path / "memory.md")
            case "log":
                print(repo._out("log", "--graph", "--date=short", "--format=%h %ad %an: %s", "-n", "30") or "No history yet.")
            case "sync":
                _sync_memory()
                print("In conflict: rigsby memory resolve" if repo.pending_conflict() else "Memory is in sync.")
            case "resolve":
                return _resolve_memory(repo)
            case _:
                if repo.pending_conflict():
                    print("(Your devices changed the same notes differently: rigsby memory resolve)")
                found = repo.notes()
                if not found:
                    print(f"No notes yet. Say \"remember …\" to Rigsby, or: rigsby memory add \"…\"  ({repo.path / 'memory.md'})")
                for i, note in enumerate(found, 1):
                    print(f"{i:3}. {note}")
    except (MemoryRepoError, ValueError, IndexError) as e:
        print(e)
        return 1
    return 0


def _resolve_memory(repo) -> int:
    """Opens the portal's conflict editor (served here, on this laptop) and waits for the resolution."""
    import webbrowser

    from rigsby_client.portal.server import PortalServer, RemoteBackend

    if not repo.pending_conflict():
        print("No memory conflict to resolve.")
        return 0
    try:
        server = PortalServer(None, RemoteBackend(None), port=0)
    except OSError as e:
        print(f"Could not start the editor: {e}")
        return 1
    server.start()
    url = f"{server.url}/#/memory"
    print(f"Resolve it in your browser: {url}  (Ctrl-C to stop)")
    webbrowser.open(url)
    try:
        while repo.pending_conflict():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
        return 130
    finally:
        server.stop()
    print("Resolved. Sharing it with your other devices…")
    _sync_memory()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rigsby",
                                     description="Control your Android phone through your Rigsby server.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("connect", help="sign this laptop in to a Rigsby server with an emailed code")
    p.add_argument("url", nargs="?", help="e.g. https://server.rigsby.rahulbaradol.in or 192.168.1.5:8770")
    p.add_argument("--email", help="your email on the server's profile (prompted if omitted)")
    p.add_argument("--name", help="a name for this laptop (default: its host name)")
    p.set_defaults(func=cmd_connect)

    sub.add_parser("disconnect", help="forget the Rigsby server").set_defaults(func=cmd_disconnect)
    sub.add_parser("status", help="server, phone and device state").set_defaults(func=cmd_status)

    p = sub.add_parser("screenshot", help="save the phone's current screen")
    p.add_argument("-o", "--output")
    p.set_defaults(func=cmd_screenshot)

    p = sub.add_parser("tree", help="print the accessibility elements on screen")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser("apps", help="list launchable apps")
    p.add_argument("filter", nargs="?")
    p.set_defaults(func=cmd_apps)

    p = sub.add_parser("launch", help="launch an app by name or package")
    p.add_argument("app")
    p.set_defaults(func=cmd_launch)

    p = sub.add_parser("tap", help="tap at device pixel coordinates")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)
    p.set_defaults(func=cmd_input)

    p = sub.add_parser("swipe", help="swipe between device pixel coordinates")
    for name in ("x1", "y1", "x2", "y2"):
        p.add_argument(name, type=int)
    p.add_argument("--duration", type=int, default=400)
    p.set_defaults(func=cmd_input)

    sub.add_parser("unlock", help="unlock the lock screen with the pattern saved on the phone").set_defaults(
        func=cmd_unlock)
    sub.add_parser("back", help="press back").set_defaults(func=cmd_input)
    sub.add_parser("home", help="press home").set_defaults(func=cmd_input)

    p = sub.add_parser("type", help="type into the focused field")
    p.add_argument("text")
    p.add_argument("--submit", action="store_true")
    p.set_defaults(func=cmd_input)

    p = sub.add_parser("run", help="let the agent accomplish an objective")
    p.add_argument("objective", nargs="*")
    p.add_argument("--max-steps", type=int, default=25)
    p.add_argument("--model", help="Claude model alias or id for the Claude Code CLI (default: sonnet)")
    p.add_argument("--dry-run", action="store_true", help="make one decision without executing it")
    p.add_argument("--always-screenshot", action="store_true",
                   help="send a screenshot every step instead of only when the model asks for one")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("listen", help="run in the background: hold fn, speak a command, release to run it")
    p.add_argument("--stt", choices=["auto", "apple", "whisper"], default="auto",
                   help="speech-to-text engine: Apple on-device (default on macOS 26+) or Whisper")
    p.add_argument("--locale", default="en-US", help="language for Apple speech recognition, e.g. en-IN")
    p.add_argument("--whisper-model", default="base.en",
                   help="Whisper model if used: tiny.en, base.en (default), small.en (more accurate), ...")
    p.add_argument("--model", help="Claude model alias or id for the Claude Code CLI (default: sonnet)")
    p.add_argument("--max-steps", type=int, default=25)
    p.add_argument("--reset-position", action="store_true", help="put the panel back at the right edge")
    p.add_argument("--no-watch", action="store_true",
                   help="don't watch the browser for sign-in pages (e.g. AWS) to offer help")
    p.add_argument("--portal-port", type=int, default=8766, help="port for the portal at http://localhost:<port>")
    p.add_argument("--no-portal", action="store_true", help="don't serve the portal")
    p.set_defaults(func=cmd_listen)

    p = sub.add_parser("portal", help="serve the portal (history, memory) without `rigsby listen`")
    p.add_argument("--port", type=int, default=8766)
    p.set_defaults(func=cmd_portal)

    p = sub.add_parser("memory", help="the notes Rigsby keeps (on this laptop, synced with your other devices)")
    msub = p.add_subparsers(dest="action")
    msub.add_parser("list", help="show the notes (default)")
    m = msub.add_parser("add", help="add a note")
    m.add_argument("text", nargs="+")
    m = msub.add_parser("forget", help="remove a note by its number")
    m.add_argument("number", type=int)
    msub.add_parser("edit", help="open memory.md in $EDITOR")
    msub.add_parser("path", help="print where memory.md is")
    msub.add_parser("log", help="the memory's history (git log)")
    msub.add_parser("sync", help="sync with your other devices now")
    msub.add_parser("resolve", help="resolve a memory conflict in the browser")
    p.set_defaults(func=cmd_memory, action=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CommandError as e:
        print(f"Phone error: {e}")
        return 1
    except ServerUnavailable as e:
        print(e)
        return 1
    except OperatorError as e:
        print(f"Connection error: {e}")
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130
