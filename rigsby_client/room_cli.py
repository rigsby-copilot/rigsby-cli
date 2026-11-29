"""`rigsby room …`: rooms from the command line.

Rooms live in the background process (`rigsby start`), which takes part in them for this laptop, so
these commands ask it through its local portal API (portal/server.py), the same as the Rooms tab.
Passkeys are asked for, hidden, unless --passkey-stdin is given; they never go on the command line.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any


class RoomCliError(Exception):
    pass


def portal_url() -> str:
    from rigsby_client import daemon

    state = daemon.running()
    if state is None:
        raise RoomCliError("Rigsby isn't running; rooms need it: rigsby start")
    url = str(state.get("portal") or "")
    if not url:
        raise RoomCliError("Rigsby runs without its portal (--no-portal), which rooms use: "
                           "rigsby stop && rigsby start")
    return url.rstrip("/")


def call(method: str, path: str, body: dict[str, Any] | None = None, *, base: str | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request((base or portal_url()) + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(request, timeout=120) as res:
            return json.loads(res.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read() or b"{}").get("error") or f"HTTP {e.code}"
        except ValueError:
            message = f"HTTP {e.code}"
        raise RoomCliError(message) from e
    except (urllib.error.URLError, OSError) as e:
        raise RoomCliError(f"Couldn't reach Rigsby's portal ({e}); is Rigsby running? rigsby status") from e


def _passkey(args: argparse.Namespace, confirm: bool = False) -> str:
    if getattr(args, "passkey_stdin", False):
        return sys.stdin.readline().rstrip("\n")
    passkey = getpass.getpass("Passkey (at least 8 characters): ")
    if confirm and getpass.getpass("Passkey again: ") != passkey:
        raise RoomCliError("The passkeys don't match.")
    return passkey


def _when(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""


def _ends(room: dict[str, Any]) -> str:
    if not room.get("expires_at"):
        return "permanent"
    return ("ends " if room["expires_at"] > time.time() else "ended ") + _when(room["expires_at"])


def _find(room_id: str, base: str | None = None) -> dict[str, Any]:
    listing = call("GET", "/api/rooms", base=base)
    for room in listing.get("current", []) + listing.get("previous", []):
        if room.get("room") == room_id.strip().lower():
            return room
    raise RoomCliError(f"You're not in a room called {room_id} (rigsby room list).")


def show(room: dict[str, Any]) -> None:
    print(f"{room['room']}  ({_ends(room)}; owner {'you' if room.get('you_own') else room.get('owner') or '?'})"
          + (f"; you left {_when(room['left_at'])}" if room.get("left_at") else ""))
    if room.get("conflict"):
        print("  ! collaboration.md changed differently on two devices: resolve it in the portal's Rooms tab")
    print("Members:")
    for m in room.get("members", []):
        who = "You" if m.get("email") == room.get("you") else (m.get("name") or m.get("email"))
        if m.get("left_at"):
            print(f"  {who} <{m.get('email')}>: left {_when(m['left_at'])}")
        else:
            print(f"  {who} <{m.get('email')}>: {m.get('responsibilities') or '(no responsibilities given)'}")
    text = room.get("collaboration") or ""
    print("collaboration.md:" + ("\n" + text.rstrip() if text.strip() else " (empty)"))


def cmd_room(args: argparse.Namespace) -> int:
    try:
        return _run(args)
    except RoomCliError as e:
        print(e)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 130


def _run(args: argparse.Namespace) -> int:
    action = args.action or "list"
    if action == "list":
        listing = call("GET", "/api/rooms")
        current, previous = listing.get("current", []), listing.get("previous", [])
        if not current and not previous:
            print("Not in any room yet. Create one: rigsby room create ID, or join one: rigsby room join ID")
        for room in current:
            people = [m for m in room.get("members", []) if not m.get("left_at")]
            print(f"{room['room']:24} {len(people)} member{'s' if len(people) != 1 else ''}, {_ends(room)}"
                  + ("  ! needs you (conflict)" if room.get("conflict") else ""))
        if previous:
            print("Previously connected:")
            for room in previous:
                print(f"  {room['room']:22} " + (f"left {_when(room['left_at'])}" if room.get("left_at") else _ends(room)))
        return 0
    base = portal_url()
    if action in ("create", "join"):
        passkey = _passkey(args, confirm=action == "create")
        body = {"action": action, "room": args.room.strip().lower(), "passkey": passkey,
                "responsibilities": args.responsibilities or ""}
        if action == "create":
            body["hours"] = args.hours or 0
        else:
            print("Checking the room with its members…")
        room = call("POST", "/api/rooms", body, base=base)
        print(("Created " if action == "create" else "Joined ") + f"{room.get('room', args.room)}.")
        if action == "create":
            print("Share its ID and passkey with the people you want in it; they run: rigsby room join "
                  f"{room.get('room', args.room)}")
        return 0
    room_id = args.room.strip().lower()
    if action == "show":
        show(_find(room_id, base))
    elif action == "leave":
        if not args.yes and input(f"Leave {room_id}? You can join again with its ID and passkey. [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
        call("POST", f"/api/rooms/{room_id}/leave", {}, base=base)
        print(f"Left {room_id}; it's under “Previously connected” now.")
    elif action == "me":
        call("PUT", f"/api/rooms/{room_id}/me", {"responsibilities": " ".join(args.responsibilities)}, base=base)
        print("Saved and shared with the room.")
    elif action == "edit":
        return _edit(room_id, base, args.file)
    return 0


def _edit(room_id: str, base: str, from_file: str | None) -> int:
    room = _find(room_id, base)
    if room.get("conflict"):
        raise RoomCliError(f"collaboration.md is in conflict: resolve it first in the portal ({base}/#/rooms/{room_id})")
    saved = room.get("collaboration") or ""
    if from_file:
        text = sys.stdin.read() if from_file == "-" else open(from_file, encoding="utf-8").read()
    else:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        with tempfile.NamedTemporaryFile("w+", suffix=f"-{room_id}-collaboration.md", delete=False, encoding="utf-8") as f:
            f.write(saved)
            path = f.name
        try:
            subprocess.call([*editor.split(), path])
            text = open(path, encoding="utf-8").read()
        finally:
            os.unlink(path)
    if text == saved:
        print("No changes.")
        return 0
    try:
        call("PUT", f"/api/rooms/{room_id}/collaboration", {"text": text, "base": saved}, base=base)
    except RoomCliError as e:
        raise RoomCliError(f"Not saved: {e} (someone changed it meanwhile; run the edit again)") from e
    print("Saved and shared with the room.")
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("room", help="rooms: work with other people's Rigsbys (create, join, show, edit, leave)")
    rsub = p.add_subparsers(dest="action")
    rsub.add_parser("list", help="your current and previous rooms (default)")
    c = rsub.add_parser("create", help="create a room (the passkey is asked for, hidden)")
    c.add_argument("room", help="an ID: 3–40 lowercase letters, digits or -")
    c.add_argument("--hours", type=float, help="a temporary room that ends after this many hours (default: permanent)")
    c.add_argument("--responsibilities", "-r", help="yours in the room, e.g. \"Backend and the API\"")
    c.add_argument("--passkey-stdin", action="store_true", help="read the passkey from stdin (for scripts)")
    j = rsub.add_parser("join", help="join a room with its ID and passkey (someone in it must be online)")
    j.add_argument("room")
    j.add_argument("--responsibilities", "-r")
    j.add_argument("--passkey-stdin", action="store_true", help="read the passkey from stdin (for scripts)")
    s = rsub.add_parser("show", help="a room's members, responsibilities and collaboration.md")
    s.add_argument("room")
    e = rsub.add_parser("edit", help="edit the shared collaboration.md in $EDITOR")
    e.add_argument("room")
    e.add_argument("--file", help="take the new text from this file instead ('-' for stdin)")
    m = rsub.add_parser("me", help="set your responsibilities in a room")
    m.add_argument("room")
    m.add_argument("responsibilities", nargs="+")
    lv = rsub.add_parser("leave", help="leave a room (it's kept under previous rooms)")
    lv.add_argument("room")
    lv.add_argument("--yes", action="store_true", help="don't ask")
    p.set_defaults(func=cmd_room, action=None)
