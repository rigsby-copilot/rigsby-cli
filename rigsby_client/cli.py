"""`rigsby`: the laptop client. The agent runs on the Rigsby server (`rigsby-server`, its URL fixed when the
client is built); `rigsby setup` signs this laptop in once, `rigsby start` runs Rigsby in the background
(daemon.py), and the other commands start runs and send phone commands through the server."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path

import threading

from rigsby_core.apps import AppCatalog
from rigsby_core.models.decision import Decision
from rigsby_core import crypto
from rigsby_core.channel import RemoteError
from rigsby_core.connection import CommandError, OperatorError
from rigsby_core.phone import Phone
from rigsby_client.server_link import (RemotePhoneConnection, ServerLink, ServerSettings, ServerUnavailable,
                                       forget_settings, load_settings, remote_run, save_settings)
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
    return ServerLink.open(sync=False)


def _phone() -> Phone:
    return Phone(RemotePhoneConnection(_link()))


def _span(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = s // size
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{s} s"


def _ago(t: float | None) -> str:
    if t is None:
        return "never"
    return "just now" if time.time() - t < 60 else f"{_span(time.time() - t)} ago"


def cmd_setup(args: argparse.Namespace) -> int:
    """Signs this laptop in to the Rigsby server once: an emailed code, then the key is kept here."""
    from rigsby_core.enroll import EnrollError
    from rigsby_client import daemon
    from rigsby_client.server_link import display_url, enroll, server_url

    from rigsby_client.server_link import clean_user_name, set_user_name

    from rigsby_client.server_link import clean_server_url

    existing = load_settings()
    try:
        if args.server:
            url = clean_server_url(args.server)
        elif existing is not None and not os.environ.get("RIGSBY_SERVER_URL", "").strip():
            url = existing.url          # signing in again: the same server unless told otherwise
        else:
            url = server_url()
    except ValueError as e:
        print(e)
        return 1
    try:
        if existing is not None and not args.email and not (args.server and url != existing.url):
            print(f"Already set up as {existing.email or '?'} on {display_url(existing.url)}"
                  + (f", as {existing.user_name}." if existing.user_name else "."))
            if input("Sign in again? [y/N] ").strip().lower() not in ("y", "yes"):
                if args.your_name or not existing.user_name:
                    name = _ask_user_name(args.your_name, existing.user_name)
                    set_user_name(name)
                    print(f"Your bots are called “{name} (rigsby)”.")
                return 0
        email = (args.email or input("Email: ")).strip()

        def ask_code(error: str | None) -> str:
            if error:
                print(error)
            else:
                print(f"Signing in to {display_url(url)}. If {email} may use this server, a 6-digit code is on its way.")
                print("  No code? This server lets in only the emails its owner allows. To use your own server: "
                      "rigsby setup --server https://your-server")
            return input("Code: ")

        key = enroll(url, email, ask_code, name=args.name)
        link = ServerLink.open(ServerSettings(url, crypto.b64(key), crypto.key_id(key), 0), sync=False)
        status = link.request("status")
        link.close()
        same_profile = existing is not None and existing.email.lower() == email.lower()
        user_name = _ask_user_name(args.your_name, existing.user_name if same_profile else "")
    except EnrollError as e:
        print(f"Not signed in: {e.message}")
        return 1
    except ServerUnavailable as e:
        print(f"Could not connect to {display_url(url)}: {e}")
        print("  Another server? rigsby setup --server https://your-server")
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 130
    from rigsby_client import profile_store

    returning = profile_store.saved(email.lower())
    if existing is not None and existing.key_id != crypto.key_id(key):
        _server_forgets(existing)   # the old key is replaced: the server needn't keep it
    from rigsby_client import connector_keys

    if existing is not None and not same_profile:
        if connector_keys.forget():   # another profile's: never lent to this one's runs
            print(f"Deleted the Slack, GitHub and Atlas keys kept here for {existing.email or 'the previous sign-in'}.")
    elif existing is not None:
        connector_keys.claim()
    save_settings(url, key, email.lower(), user_name)
    print(f"Signed in to {display_url(url)} as {email.lower()} (this laptop's fingerprint {crypto.key_id(key)}).")
    print(f"Your bots are called “{clean_user_name(user_name)} (rigsby)”.")
    print(f"Phone: {_phone_line(status)}")
    if returning:
        print(f"Welcome back: using the memory, rooms and jobs this laptop kept for {email.lower()}.")
    elif existing is not None and existing.email and existing.email != email.lower():
        print(f"Starting fresh for {email.lower()}; {existing.email}'s memory, rooms and jobs stay here as a backup.")
    if returning:
        _sync_memory(report=True)   # catch up with the profile's other devices now
    state = daemon.running()
    if state is not None:
        daemon.stop()
        pid, message = daemon.spawn(list(state.get("args") or []))
        print("Restarted Rigsby in the background with the new sign-in." if pid else message)
    else:
        print("Start Rigsby in the background: rigsby start")
    return 0


def _ask_user_name(given: str | None, current: str = "") -> str:
    """Your name, for your Rigsby's bots ("<name> (rigsby)" in Slack and other messaging apps)."""
    from rigsby_client.server_link import clean_user_name

    name = clean_user_name(given or "")
    while not name:
        hint = f" [{current}]" if current else ""
        name = clean_user_name(input(f"Your name, for your Rigsby's bots (e.g. in Slack){hint}: ") or current)
    return name


def _signed_in():
    """Slack, GitHub and Atlas keys only after this laptop has signed in to the Rigsby server."""
    settings = load_settings()
    if settings is None:
        print("Sign in to your Rigsby server first: rigsby setup")
        return None
    if not settings.user_name:
        print("Rigsby doesn't know your name yet, and your bots are named after you: rigsby setup")
        return None
    return settings


def _server_forgets(settings) -> bool:
    """Ask the server to forget this laptop's key (`device.signout`); False if it couldn't be told."""
    try:
        link = ServerLink(settings)
        link.sync_on_connect = False
        link.connect()
        try:
            link.request("device.signout", {}, timeout=15)
        finally:
            link.close()
        return True
    except Exception as e:  # noqa: BLE001 - offline, or an older server: sign out here anyway
        print(f"Couldn't tell the server ({e}); it lists this laptop until `rigsby-server unpair "
              f"{settings.key_id}`, but the key is deleted here, so it can't connect with it.")
        return False


def cmd_signout(args: argparse.Namespace) -> int:
    """Signs this laptop out: the server forgets it, its key and your Slack/GitHub/Atlas keys are
    deleted. Your memory, rooms and jobs stay here as a backup for your profile only (profile_store.py)."""
    from rigsby_client import connector_keys, daemon

    if daemon.stop():
        print("Stopped Rigsby.")
    settings = load_settings()
    if settings is None:
        print("This laptop is not signed in.")
        return 0
    if _server_forgets(settings):
        print("The server forgot this laptop.")
    forget_settings()
    print("Signed this laptop out (its key is deleted).")
    if connector_keys.forget():
        print("Deleted the Slack, GitHub and Atlas keys kept on this laptop.")
    if settings.email:
        print(f"Your memory, rooms and jobs stay on this laptop for {settings.email} only. Anyone else who "
              f"signs in here starts fresh; signing in as {settings.email} again picks them up.")
    return 0


def _start_options(args: argparse.Namespace) -> list[str]:
    """The `rigsby start` options, for the background process (and restarts)."""
    out = ["--stt", args.stt, "--locale", args.locale, "--whisper-model", args.whisper_model,
           "--max-steps", str(args.max_steps), "--portal-port", str(args.portal_port)]
    if args.model:
        out += ["--model", args.model]
    for flag in ("no_watch", "no_portal", "no_voice"):
        if getattr(args, flag):
            out.append("--" + flag.replace("_", "-"))
    return out


def cmd_start(args: argparse.Namespace) -> int:
    from rigsby_client import daemon

    if args.reset_position and sys.platform == "darwin":
        from rigsby_client.voice.overlay import _position_file

        _position_file().unlink(missing_ok=True)
        print("The panel will appear at the right edge again.")
    if args.foreground:
        return _run_foreground(args)
    if load_settings() is None:
        print("This laptop is not set up yet. Run: rigsby setup")
        return 1
    if (state := daemon.running()) is not None:
        print(f"Rigsby is already running (pid {state['pid']}, since {_ago(state.get('started_at'))}). "
              "Restart it: rigsby stop, then rigsby start")
        return 0
    pid, message = daemon.spawn(_start_options(args))
    if pid is None:
        print(message)
        return 1
    print(f"Rigsby is running in the background (pid {pid}): {message}.")
    print(f"Log: {daemon.log_path()}   Stop it: rigsby stop   Check it: rigsby status")
    return 0


def _run_foreground(args: argparse.Namespace) -> int:
    from rigsby_client import daemon

    portal_port = None if args.no_portal else args.portal_port
    listener = None
    if not args.no_voice and sys.platform == "darwin":
        try:
            from rigsby_client.voice.listener import Listener

            listener = Listener
        except ImportError as e:
            print(f"Voice is off: it needs the voice extras (python3 install.py client). ({e})", flush=True)
    elif not args.no_voice:
        # Windows and Linux: hold Ctrl to talk, Ctrl+Alt+C to share the clipboard (voice/desktop.py).
        try:
            import faster_whisper  # noqa: F401
            import pynput  # noqa: F401
            import sounddevice  # noqa: F401

            from rigsby_client.voice.desktop import DesktopListener

            def listener(**kwargs):
                return DesktopListener(whisper_model=kwargs["whisper_model"], claude_model=kwargs["claude_model"],
                                       max_steps=kwargs["max_steps"], portal_port=kwargs["portal_port"],
                                       heartbeat=kwargs["heartbeat"])
        except (ImportError, OSError) as e:  # OSError: sounddevice without the PortAudio library
            print("Voice and the Ctrl+Alt+C clipboard shortcut are off: they need the voice extras "
                  f"(python3 install.py client, or pip install \"rigsby[voice,whisper]\"). ({e})", flush=True)
    heartbeat = daemon.Heartbeat("voice" if listener else "background", _start_options(args))
    try:
        if listener is None:
            return daemon.run_headless(heartbeat, portal_port)
        return listener(whisper_model=args.whisper_model, claude_model=args.model, max_steps=args.max_steps,
                        stt=args.stt, locale=args.locale, watch_browser=not args.no_watch,
                        portal_port=portal_port, heartbeat=heartbeat).run()
    finally:
        heartbeat.close()


def cmd_stop(args: argparse.Namespace) -> int:
    from rigsby_client import daemon

    print("Stopped Rigsby." if daemon.stop() else "Rigsby is not running.")
    return 0


def cmd_portal(args: argparse.Namespace) -> int:
    """Opens the portal the background process serves, in the default browser."""
    import webbrowser

    from rigsby_client import daemon

    state = daemon.running()
    if state is None:
        print("Rigsby is not running. Start it: rigsby start")
        return 1
    url = str(state.get("portal") or "")
    if not url:
        print("Rigsby is running without its portal (--no-portal, still starting, or its port is in use). "
              "Restart it: rigsby stop, then rigsby start")
        return 1
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error:
        opened = False
    print(f"Portal: {url}" if opened else f"Couldn't open a browser; go to {url}")
    return 0 if opened else 1


def cmd_clip(args: argparse.Namespace) -> int:
    """Sends text to your other online devices' clipboards: the arguments, else piped input, else this clipboard."""
    from rigsby_client import clipboard

    try:
        if args.text:
            text = " ".join(args.text)
        elif not sys.stdin.isatty():
            text = sys.stdin.read()
        else:
            text = clipboard.read()
        link = _link()
        try:
            result = clipboard.send(link, text)
        finally:
            link.close()
    except (ValueError, clipboard.ClipboardUnavailable) as e:
        print(e)
        return 1
    print(clipboard.sent_message(result))
    return 0 if result.get("to") else 1


def cmd_job(args: argparse.Namespace) -> int:
    """Hands a prompt to a laptop with Claude Code (this one or another), now or at a time."""
    from rigsby_client import jobs_cli

    prompt = " ".join(args.prompt) if args.prompt else (sys.stdin.read() if not sys.stdin.isatty() else "")
    if not prompt.strip():
        print('What should Claude Code do? rigsby job "fix the failing test" [--dir ~/project] [--at 18:30]')
        return 1
    try:
        said = args.at or ""
        if args.every:
            said = args.every if jobs_cli.parse_repeat(args.every) else f"every {args.every}"
        # How often it repeats is read by the laptop that runs it; a time is this laptop's.
        repeat = said if said and jobs_cli.parse_repeat(said) else ""
        run_at = jobs_cli.parse_when(said) if said and not repeat else 0.0
    except ValueError as e:
        print(e)
        return 1
    link = _link()
    try:
        job = link.request("jobs.create", {"prompt": prompt, "laptop": args.laptop or "",
                                           "folder": jobs_cli.folder_arg(args.dir), "run_at": run_at,
                                           "when": repeat, "past": args.past or ""}, timeout=90)
        if args.past and not job.get("past_hours"):   # an older server dropped it
            link.request("jobs.cancel", {"id": job["id"]}, timeout=60)
            print("The Rigsby server is too old to give a job your past jobs, so the job was cancelled. Update the server.")
            return 1
        print(f"Job {job['id']} is on {job['laptop_name']} ({jobs_cli.status_text(job)}) in {job['folder']}.")
        if not args.wait:
            print(f"Follow it: rigsby jobs show {job['id']}")
            return 0
        done = jobs_cli.follow(link, job["id"])
    finally:
        link.close()
    if done is None:
        print("The job is no longer listed (its laptop went offline?).")
        return 1
    jobs_cli.print_job(done)
    return 0 if done.get("status") == "done" else 1


def cmd_jobs(args: argparse.Namespace) -> int:
    from rigsby_client import jobs_cli

    link = _link()
    try:
        if args.action == "cancel":
            job = link.request("jobs.cancel", {"id": args.id}, timeout=60)
            print(f"Job {job['id']} on {job['laptop_name']}: {job['status']}."
                  + (" It won't repeat any more." if job.get("repeat") and job.get("status") == "cancelled" else ""))
            return 0
        if args.action == "show":
            job = jobs_cli.find(link, args.id)
            if job is None:
                print(f"No single job {args.id!r} on the laptops online (rigsby jobs lists them).")
                return 1
            if args.wait and job.get("status") not in ("done", "failed", "cancelled", "interrupted"):
                job = jobs_cli.follow(link, job["id"]) or job
            jobs_cli.print_job(job)
            return 0
        jobs_cli.print_list(link.request("jobs.list", {}, timeout=60))
        return 0
    finally:
        link.close()


def _phone_line(status: dict) -> str:
    phone = status.get("phone") or {}
    if not status.get("phone_paired"):
        return "not signed in (in the Rigsby app: Sign in with email)"
    if not phone.get("connected"):
        return "signed in, not connected (start Rigsby in the app on the phone)"
    return f"connected for {_span(phone.get('connected_for_s', 0))} (app {phone.get('version') or '?'})"


def cmd_status(args: argparse.Namespace) -> int:
    from rigsby_client import daemon
    from rigsby_client.memory_repo import MemoryRepoError
    from rigsby_client.server_link import display_url

    state = daemon.running()
    if state is None:
        print("Rigsby:  not running (rigsby start)")
    else:
        conn = "connected to the server" if state.get("connected") else f"not connected: {state.get('message')}"
        mode = "push-to-talk on" if state.get("mode") == "voice" else "no voice"
        print(f"Rigsby:  running since {_ago(state.get('started_at'))} (pid {state['pid']}, {mode}), {conn}")
        if state.get("portal"):
            print(f"Portal:  {state['portal']}")
    settings = load_settings()
    if settings is None:
        print("Account: not set up (rigsby setup)")
    else:
        print(f"Account: {settings.email or '?'} on {display_url(settings.url)} (this laptop's fingerprint {settings.key_id})")
        print(f"You:     {settings.user_name + ' (your bots: ' + settings.user_name + ' (rigsby))' if settings.user_name else 'no name yet (rigsby setup)'}")
    try:
        repo = _memory_repo()
        n = len(repo.notes())
        line = f"{n} note{'' if n == 1 else 's'}, changed {_ago(repo.last_changed())}, synced {_ago(repo.last_synced())}"
        if repo.pending_conflict():
            line += "; CONFLICT between devices (rigsby memory resolve)"
        print(f"Memory:  {line}")
    except MemoryRepoError as e:
        print(f"Memory:  {e}")
    print(f"Jobs:    {_jobs_line(state is not None)}")
    from rigsby_client import connector_keys

    for line in connector_keys.describe():
        print(line)
    if settings is None:
        return 0 if state else 1
    try:
        link = ServerLink.open(settings, sync=False)
    except ServerUnavailable as e:
        print(f"Server:  {e}")
        return 1
    try:
        return _server_status(link)
    finally:
        link.close()


def _jobs_line(running: bool) -> str:
    """Whether this laptop takes Claude Code jobs (it must have Claude Code), and what it holds."""
    from rigsby_client.jobs import LaptopJobs, check_access

    ok, reason = check_access()
    if not ok:
        return f"not taken here: {reason}"
    held = LaptopJobs(access=lambda: (ok, reason)).list()
    active = [j for j in held if j.active]
    line = "taken here (Claude Code is signed in)" if running else "taken here once Rigsby runs (rigsby start)"
    return line + (f"; {len(active)} queued or running (rigsby jobs)" if active else "")


def _server_status(link: ServerLink) -> int:
    status = link.request("status")
    print(f"Phone:   {_phone_line(status)}")
    if status.get("run"):
        print(f"Running now: “{status['run']['objective']}”")
    if not (status.get("phone") or {}).get("connected"):
        return 0
    phone = Phone(RemotePhoneConnection(link))
    info = phone.device_info()
    print(f"Device:  {info.manufacturer} {info.model}, Android {info.android_version} (API {info.sdk_int})")
    print(f"Screen:  {info.width}x{info.height} @ {info.density_dpi}dpi, rotation {info.rotation}")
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


def run_objective(objective: str, *, source: str = "cli", model: str | None = None, max_steps: int | None = None):
    """Runs `objective` here, in the terminal (approvals and questions are asked here). Ctrl-C stops it."""
    link = _link()
    cancel = threading.Event()
    print(f"Objective: {objective}  (Ctrl-C to stop)")
    result: list = []
    worker = threading.Thread(target=lambda: result.append(remote_run(
        link, objective, ConsoleUI(), cancel=cancel, source=source, model=model, max_steps=max_steps)), daemon=True)
    worker.start()
    try:
        while worker.is_alive():
            worker.join(0.25)
    except KeyboardInterrupt:
        print("\nStopping after the current action…")
        cancel.set()
        worker.join(30)
    return result[0] if result else None


def cmd_run(args: argparse.Namespace) -> int:
    objective = " ".join(args.objective).strip() or input("What should Rigsby do? ").strip()
    if not objective:
        return 1
    from rigsby_client import sites

    from rigsby_client.memory_repo import MemoryRepoError

    try:
        site = None if args.dry_run else sites.handle(objective, _memory_repo, on_saved=_sync_memory)
    except MemoryRepoError:  # e.g. no git: the agent takes it
        site = None
    if site is not None:
        print(site.message)
        return 0 if site.ok else 1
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


def _memory_repo():
    from rigsby_client.memory_sync import open_repo

    settings = load_settings()
    return open_repo(settings.email if settings else "")


def _sync_memory(report: bool = False) -> None:
    """Share this laptop's memory with your other devices now. The server passes history only between
    devices online at the same moment, so say plainly when there was nobody to sync with."""
    from rigsby_client import daemon

    settings = load_settings()
    if settings is None:
        print("Saved on this laptop only: it isn't set up with the server yet (rigsby setup).")
        return
    try:
        link = ServerLink(settings)
        link.sync_on_connect = False
        link.connect()
    except ServerUnavailable as e:
        print(f"Saved on this laptop; not synced now ({e}).")
        return
    try:
        result = link.request("sync.announce", {}, timeout=180.0)
    except Exception as e:  # noqa: BLE001 - an error from the server, or the connection dropped
        print(f"Not synced: {e}")
        return
    finally:
        link.close()
    result = result or {}
    if result.get("conflicts"):
        print("Your devices changed the same notes differently: rigsby memory resolve")
    others = int(result.get("devices", 0)) - 1
    if "devices" not in result:
        if report:
            print("Sync requested (this server doesn't report how many devices took part; update it).")
    elif others < 1:
        print("No other device was online, so there was nothing to sync with. Devices sync only while both "
              "are connected: keep Rigsby running on the other laptop (rigsby start) or on the phone.")
        if daemon.running() is None:
            print("Rigsby isn't running in the background here either: rigsby start")
    elif report:
        moved = int(result.get("transfers", 0))
        print(f"Synced with {others} other device{'s' if others != 1 else ''}"
              f"{f' ({moved} update' + ('s' if moved != 1 else '') + ')' if moved else ', nothing new'}.")


SLACK_STEPS = """\
1. api.slack.com/apps > Create New App > From a manifest > your workspace, and paste the manifest
   (rigsby slack manifest). It names the app after you and turns on Socket Mode and the agent pane.
2. Basic Information > App-Level Tokens > Generate, with the connections:write scope: the app token (xapp-).
3. Install App > Install to Workspace: the bot token (xoxb-) and the user token (xoxp-).
Nothing else is needed (no client secret, signing secret or verification token: with Socket Mode,
Slack's events come to this laptop over its own connection). Press Enter to keep a token as it is."""


def cmd_slack(args: argparse.Namespace) -> int:
    from rigsby_client import connector_keys as keys

    if args.action in ("setup", "manifest", "signoff"):
        settings = _signed_in()
        if settings is None:
            return 1
    try:
        if args.action == "manifest":
            print(json.dumps(keys.slack_manifest(settings.user_name), indent=2))
            return 0
        if args.action == "setup":
            print(SLACK_STEPS)
            keys.set_slack(user_token=getpass.getpass("User token (xoxp-…): ").strip(),
                           bot_token=getpass.getpass("Bot token (xoxb-…): ").strip(),
                           app_token=getpass.getpass("App token (xapp-…): ").strip())
            print("Saved on this laptop only. Rigsby picks it up by itself; message the Rigsby app in Slack to try it.")
        elif args.action == "remove":
            print("Removed." if keys.remove("slack") else "Slack isn't set up here.")
        elif args.action == "signoff":
            keys.set_signoff("" if args.off else " ".join(args.text))
    except keys.KeysError as e:
        print(e)
        return 1
    print(keys.describe()[0])
    return 0


def cmd_github(args: argparse.Namespace) -> int:
    from rigsby_client import connector_keys as keys

    if args.action in ("token", "repo") and _signed_in() is None:
        return 1
    try:
        if args.action == "token":
            print("A fine-grained token (github.com/settings/personal-access-tokens) with Actions: read and write "
                  "on your repositories, or a classic one with repo and workflow.")
            keys.set_github(token=getpass.getpass("GitHub token: "))
        elif args.action == "repo":
            keys.set_github(default_repo=args.repo)
        elif args.action == "remove":
            print("Removed." if keys.remove("github") else "GitHub isn't set up here.")
    except keys.KeysError as e:
        print(e)
        return 1
    print(keys.describe()[1])
    return 0


def cmd_atlas(args: argparse.Namespace) -> int:
    from rigsby_client import connector_keys as keys

    if args.action == "setup" and _signed_in() is None:
        return 1
    try:
        if args.action == "setup":
            keys.check_atlas_url(args.url)
            keys.set_atlas(args.url, getpass.getpass("Atlas API token (`atlas token`): "))
        elif args.action == "remove":
            print("Removed." if keys.remove("atlas") else "Atlas isn't set up here.")
    except keys.KeysError as e:
        print(e)
        return 1
    print(keys.describe()[2])
    return 0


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
                _sync_memory(report=True)
                if repo.pending_conflict():
                    print("In conflict: rigsby memory resolve")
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
                                     description="Rigsby on this laptop. First: rigsby setup, then rigsby start.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="sign this laptop in to your Rigsby server (an emailed code), once")
    p.add_argument("--email", help="your email on the server's profile (prompted if omitted)")
    p.add_argument("--name", help="a name for this laptop (default: its host name)")
    p.add_argument("--your-name", help="your name, for your bots: “<name> (rigsby)” (asked for if omitted)")
    p.add_argument("--server", metavar="URL",
                   help="the Rigsby server to sign in to, e.g. https://rigsby.example.com (default: the one this "
                        "laptop is signed in to, else the one built in); kept for later commands")
    p.set_defaults(func=cmd_setup)
    sub.add_parser("signout", help="stop Rigsby and delete this laptop's key").set_defaults(func=cmd_signout)

    p = sub.add_parser("start", help="run Rigsby in the background: server connection, memory sync, portal, push-to-talk")
    p.add_argument("--foreground", action="store_true", help="run in this terminal instead (Ctrl-C stops it)")
    p.add_argument("--no-voice", action="store_true", help="no push-to-talk (only the connection, memory and portal)")
    p.add_argument("--stt", choices=["auto", "apple", "whisper"], default="auto",
                   help="speech-to-text: Apple's on-device recognizer, or Whisper (default: Apple when available)")
    p.add_argument("--locale", default="en-US", help="language for Apple speech recognition, e.g. en-IN")
    p.add_argument("--whisper-model", default="base.en",
                   help="faster-whisper model: tiny.en, base.en, small.en, ... (--stt whisper)")
    p.add_argument("--model", help="Claude model alias or id for the Claude Code CLI (default: sonnet)")
    p.add_argument("--max-steps", type=int, default=25)
    p.add_argument("--reset-position", action="store_true", help="put the panel back at the right edge")
    p.add_argument("--no-watch", action="store_true",
                   help="don't watch the browser for the sites in memory.md's browser rules")
    p.add_argument("--portal-port", type=int, default=8766, help="port for the portal at http://localhost:<port>")
    p.add_argument("--no-portal", action="store_true", help="don't serve the portal")
    p.set_defaults(func=cmd_start)
    sub.add_parser("stop", help="stop Rigsby in the background").set_defaults(func=cmd_stop)
    sub.add_parser("portal", help="open the portal in your default browser").set_defaults(func=cmd_portal)
    p = sub.add_parser("clip", help="send this clipboard (or the given text) to your other devices' clipboards")
    p.add_argument("text", nargs="*", help="text to send instead of the clipboard (or pipe it in)")
    p.set_defaults(func=cmd_clip)
    p = sub.add_parser("job", help="hand Claude Code work to a laptop that has Claude Code, now or at a time")
    p.add_argument("prompt", nargs="*", help="what Claude Code should do (or pipe it in)")
    p.add_argument("--laptop", help="the laptop to run it on, by name (default: any with Claude Code, least busy)")
    p.add_argument("--dir", help="the folder to run it in, on that laptop (default: its home folder)")
    times = p.add_mutually_exclusive_group()
    times.add_argument("--at", help="when: 18:30, 'in 2h', '2026-11-29 09:00' (default: now)")
    times.add_argument("--every", help="repeat it: 'day 19:00', 'weekday 9:00, 18:00', 'mon, thu 10:00', '2h' (instead of --at)")
    p.add_argument("--past", help="give it your past jobs, as of when it starts: '24h', '7d' or 'all'")
    p.add_argument("--wait", action="store_true", help="follow it here until it ends")
    p.set_defaults(func=cmd_job)
    p = sub.add_parser("jobs", help="your Claude Code jobs on the laptops online (show ID, cancel ID)")
    jsub = p.add_subparsers(dest="action")
    jsub.add_parser("list", help="the jobs and which laptops take them (default)")
    j = jsub.add_parser("show", help="one job: its prompt, progress and result")
    j.add_argument("id")
    j.add_argument("--wait", action="store_true", help="follow it until it ends")
    j = jsub.add_parser("cancel", help="cancel a queued or running job")
    j.add_argument("id")
    p.set_defaults(func=cmd_jobs, action=None)
    sub.add_parser("status", help="is Rigsby running, your account, memory, server and phone").set_defaults(
        func=cmd_status)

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

    p = sub.add_parser("slack", help="your Slack agent app's tokens (kept on this laptop)")
    ssub = p.add_subparsers(dest="action")
    ssub.add_parser("status", help="which tokens are set (default)")
    ssub.add_parser("setup", help="set the user, bot and app tokens (asked for, hidden)")
    ssub.add_parser("manifest", help="print the Slack app manifest to create the app from")
    ssub.add_parser("remove", help="forget the Slack tokens")
    so = ssub.add_parser("signoff", help="a line added to every message Rigsby sends")
    so.add_argument("text", nargs="*")
    so.add_argument("--off", action="store_true", help="no sign-off")
    p.set_defaults(func=cmd_slack, action=None)

    p = sub.add_parser("github", help="your GitHub token, for GitHub Actions (kept on this laptop)")
    gsub = p.add_subparsers(dest="action")
    gsub.add_parser("status", help="whether a token is set (default)")
    gsub.add_parser("token", help="set the token (asked for, hidden)")
    gr = gsub.add_parser("repo", help="the repository to use when you name none ('' clears it)")
    gr.add_argument("repo", help="owner/name")
    gsub.add_parser("remove", help="forget the token")
    p.set_defaults(func=cmd_github, action=None)

    p = sub.add_parser("atlas", help="your Atlas server's URL and token (kept on this laptop)")
    asub = p.add_subparsers(dest="action")
    asub.add_parser("status", help="whether Atlas is set up (default)")
    aa = asub.add_parser("setup", help="set Atlas's URL; the token is asked for, hidden")
    aa.add_argument("url", help="https on its public name, e.g. https://atlas.example.com")
    asub.add_parser("remove", help="forget Atlas")
    p.set_defaults(func=cmd_atlas, action=None)

    from rigsby_client.room_cli import add_parser as add_room_parser

    add_room_parser(sub)

    from rigsby_client.phone_app import add_parser as add_phone_app_parser

    add_phone_app_parser(sub)

    from rigsby_client.updater import add_parser as add_update_parser

    add_update_parser(sub)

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


def _printable_output() -> None:
    """Windows gives redirected output (the background process's log) an encoding without ⚠, → or most names:
    printing those would raise in the middle of, say, an approval."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                if sys.platform == "win32" and not stream.isatty():
                    stream.reconfigure(encoding="utf-8", errors="replace")
                else:
                    stream.reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _printable_output()
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CommandError as e:
        print(f"Phone error: {e}")
        return 1
    except ServerUnavailable as e:
        print(e)
        return 1
    except RemoteError as e:
        if e.kind == "unknown_method":
            print("The Rigsby server is older than this laptop's Rigsby: update it and restart it.")
        else:
            print(e.message or e.kind)
        return 1
    except OperatorError as e:
        print(f"Connection error: {e}")
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130
