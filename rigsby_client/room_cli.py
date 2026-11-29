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
    if room.get("duplicate_of"):
        print(f"  ! Another room with this ID and passkey already existed (created by {room['duplicate_of'].get('owner')}); "
              "the two are never merged. Leave this one and create a room with a new ID.")
    if room.get("snapshot"):
        print(f"  A read-only backup from when you left, not the live room: {room['snapshot']}")
    print("Members:")
    for m in room.get("members", []):
        who = "You" if m.get("email") == room.get("you") else (m.get("name") or m.get("email"))
        if m.get("left_at"):
            print(f"  {who} <{m.get('email')}>: left {_when(m['left_at'])}")
        else:
            print(f"  {who} <{m.get('email')}>: {m.get('responsibilities') or '(no responsibilities given)'}")
    text = room.get("collaboration") or ""
    print("collaboration.md:" + ("\n" + text.rstrip() if text.strip() else " (empty)"))
    messages = room.get("messages") or []
    if messages:
        print(f"Latest messages (all: rigsby room messages {room['room']}):")
        print_messages(room, messages[-5:])


def print_messages(room: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    you = room.get("you")
    for m in messages:
        who = "You" if m.get("from") == you else m.get("name") or m.get("from")
        if m.get("via") == "rigsby":
            who += " (via Rigsby)"
        to = ", ".join("you" if t == you else t for t in m.get("to") or []) or "everyone"
        kind = m.get("kind") or "message"
        if kind == "request":
            print(f"  {_when(m.get('at'))}  {who} asks {to}'s Rigsby  [request {m['id'][:8]}]")
        elif kind == "reply":
            print(f"  {_when(m.get('at'))}  {who} → {to}: {m.get('status')} (request {str(m.get('re', ''))[:8]})")
        else:
            print(f"  {_when(m.get('at'))}  {who} → {to}")
        for line in str(m.get("text") or "").splitlines() or [""]:
            print(f"      {line}")


def _status(r: dict[str, Any]) -> str:
    return r["status"] + (f" {_when(r.get('replied_at'))}" if r.get("replied_at") else "")


def print_requests(listing: dict[str, Any]) -> None:
    incoming, outgoing = listing.get("incoming", []), listing.get("outgoing", [])
    pending = [r for r in incoming if r["status"] == "pending"]
    print("For you:" if incoming else "No requests for you.")
    for r in incoming:
        print(f"  [{r['id'][:8]}] {r['name']} in {r['room']}, {_when(r['at'])}: {_status(r)}")
        print(f"      {r['text']}")
        if r.get("reply"):
            print(f"      → {r['reply']}")
    if pending:
        print(f"Accept one (it runs here, and asks you before each sensitive step): rigsby room accept {pending[0]['id'][:8]}"
              f"\nOr decline it: rigsby room decline {pending[0]['id'][:8]} \"reason\"")
    if outgoing:
        print("Yours:")
        for r in outgoing[:20]:
            print(f"  [{r['id'][:8]}] to {', '.join(r['to'])} in {r['room']}, {_when(r['at'])}: {_status(r)}")
            print(f"      {r['text']}")
            if r.get("reply"):
                print(f"      → {r['reply']}")


def request_objective(r: dict[str, Any]) -> str:
    """The run's objective for a request the user accepted: their own now, said plainly who asked."""
    return (f"{r['name']} <{r['from']}> asked, through the room {r['room']}, for this, and I accepted: {r['text']}\n"
            "Do it for me. If anything about it is unclear or looks wrong, ask me before acting.")


def accept(request_id: str, base: str, *, yes: bool = False, run=None) -> int:
    """Accept a request for you: shows it, asks, then runs it here and tells the room how it went."""
    listing = call("GET", "/api/rooms/requests", base=base)
    wanted = request_id.strip().lower()
    found = [r for r in listing.get("incoming", []) if r["id"].startswith(wanted)] if len(wanted) >= 4 else []
    if len(found) != 1:
        raise RoomCliError(f"No single request {request_id} for you (rigsby room requests lists them)."
                           if not found else f"More than one request starts with {request_id}; give more of its ID.")
    r = found[0]
    if r["status"] != "pending":
        raise RoomCliError(f"That request is already {r['status']}.")
    print(f"{r['name']} <{r['from']}> asks your Rigsby, in {r['room']}:\n  {r['text']}")
    print("It runs here as if you had asked; Rigsby still asks you before each sensitive step.")
    if not yes and input("Run it now? [y/N] ").strip().lower() not in ("y", "yes"):
        print(f"Not run. Decline it with: rigsby room decline {r['id'][:8]} \"reason\"")
        return 1
    call("POST", f"/api/rooms/requests/{r['id']}/reply", {"status": "accepted"}, base=base)
    from rigsby_client.cli import run_objective

    task = (run or run_objective)(request_objective(r), source="room_request")
    ok = task is not None and task.status.value == "completed"
    summary = task.summary if task is not None else "The run did not report an end."
    call("POST", f"/api/rooms/requests/{r['id']}/reply", {"status": "done" if ok else "failed", "text": summary},
         base=base)
    print(f"Told {r['name']}: {'done' if ok else 'failed'}.")
    return 0 if ok else 1


def _shared_room(who: str, room: str | None, base: str) -> str:
    """The one current room you share with `who` (a name or email), for the msg/ask shortcuts."""
    if room:
        return room.strip().lower()
    listing = call("GET", "/api/rooms", base=base)
    w = who.strip().lower()
    rooms = []
    for r in listing.get("current", []):
        for m in r.get("members", []):
            if m.get("left_at") or m.get("email") == r.get("you"):
                continue
            name = str(m.get("name") or "").lower()
            if m.get("email", "").lower() == w or name == w or name.startswith(w):
                rooms.append(r["room"])
                break
    if not rooms:
        raise RoomCliError(f"You're not in a room with {who}. Rigsby can only reach other people through a room "
                           "you share (rigsby room create / join).")
    if len(rooms) > 1:
        raise RoomCliError(f"You share several rooms with {who} ({', '.join(rooms)}); say which: --room {rooms[0]}")
    return rooms[0]


def cmd_msg(args: argparse.Namespace) -> int:
    """`rigsby msg WHO TEXT`: a message to someone, through the room you share with them."""
    try:
        base = portal_url()
        room = _shared_room(args.who, args.room, base)
        text = sys.stdin.read() if args.text == ["-"] else " ".join(args.text)
        kind = "request" if args.request else "message"
        m = call("POST", f"/api/rooms/{room}/messages", {"text": text, "to": [args.who], "kind": kind}, base=base)
        if kind == "request":
            print(f"Asked {', '.join(m.get('to') or [args.who])}'s Rigsby in {room} [request {m['id'][:8]}]. "
                  "Nothing runs until they accept; you'll be told how it went (rigsby room requests).")
        else:
            print(f"Sent to {', '.join(m.get('to') or [args.who])} in {room}.")
        return 0
    except RoomCliError as e:
        print(e)
        return 1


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
                  + ("  ! needs you (conflict)" if room.get("conflict") else "")
                  + ("  ! duplicate ID: rigsby room show " + room["room"] if room.get("duplicate_of") else ""))
        if previous:
            print("Previously connected:")
            for room in previous:
                print(f"  {room['room']:22} " + (f"left {_when(room['left_at'])}" if room.get("left_at") else _ends(room)))
        return 0
    base = portal_url()
    if action == "requests":
        print_requests(call("GET", "/api/rooms/requests", base=base))
        return 0
    if action == "accept":
        return accept(args.request, base, yes=args.yes)
    if action == "decline":
        r = call("POST", f"/api/rooms/requests/{args.request.strip().lower()}/reply",
                 {"status": "declined", "text": " ".join(args.reason)}, base=base)
        print(f"Declined; {r.get('name', 'they')} will be told.")
        return 0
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
        if not args.responsibilities:
            room = _find(room_id, base)
            me = next((m for m in room.get("members", []) if m.get("email") == room.get("you")), {})
            print(f"Your responsibilities in {room_id}: {me.get('responsibilities') or '(none yet)'}")
            print(f'Set them: rigsby room me {room_id} "Backend and the API"')
            return 0
        call("PUT", f"/api/rooms/{room_id}/me", {"responsibilities": " ".join(args.responsibilities)}, base=base)
        print("Saved and shared with the room.")
    elif action == "send":
        text = sys.stdin.read() if args.text == ["-"] else " ".join(args.text)
        m = call("POST", f"/api/rooms/{room_id}/messages", {"text": text, "to": args.to or []}, base=base)
        print(f"Sent to {', '.join(m.get('to') or []) or 'everyone'} in {room_id}.")
    elif action == "ask":
        text = sys.stdin.read() if args.text == ["-"] else " ".join(args.text)
        m = call("POST", f"/api/rooms/{room_id}/messages", {"text": text, "to": [args.to], "kind": "request"}, base=base)
        print(f"Asked {', '.join(m.get('to') or [args.to])}'s Rigsby in {room_id} [request {m['id'][:8]}]. "
              "Nothing runs until they accept; you'll be told how it went (rigsby room requests).")
    elif action == "messages":
        room = _find(room_id, base)
        messages = room.get("messages") or []
        if not messages:
            print(f'No messages in {room_id} yet. Send one: rigsby room send {room_id} "Hi all"')
        print_messages(room, messages[-args.last:] if args.last > 0 else messages)
    elif action == "edit":
        return _edit(room_id, base, args.from_file)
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


EXAMPLES = """\
examples:
  rigsby room create alaiy -r "Backend and the API"
  rigsby room join alaiy
  rigsby room show alaiy
  rigsby room edit alaiy
  rigsby room me alaiy "Design and the website"
  rigsby room send alaiy "API is deployed to staging"
  rigsby room send alaiy --to priya "Can you review the login screen?"
  rigsby room messages alaiy
  rigsby room ask alaiy --to priya "Run the staging deploy"
  rigsby room requests
  rigsby room accept 1a2b3c4d
  rigsby msg priya "Lunch at 1?"            (shortcut: through the room you share)
  rigsby ask priya "Run the staging deploy" (shortcut)
  rigsby room leave alaiy
"""


def add_parser(sub) -> None:
    p = sub.add_parser("room", help="rooms: work with other people's Rigsbys (create, join, show, edit, send, leave)",
                       description="Rooms: work with other people's Rigsbys. ROOM is the room's ID.",
                       epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    rsub = p.add_subparsers(dest="action", metavar="COMMAND")
    rsub.add_parser("list", help="your current and previous rooms (default)")

    def room_arg(parser, help_text="the room's ID"):
        parser.add_argument("room", metavar="ROOM", help=help_text)

    c = rsub.add_parser("create", help="create a room (the passkey is asked for, hidden)",
                        epilog='e.g. rigsby room create alaiy -r "Backend and the API"')
    room_arg(c, "a new ID: 3–40 lowercase letters, digits or -")
    c.add_argument("--hours", type=float, help="a temporary room that ends after this many hours (default: permanent)")
    c.add_argument("--responsibilities", "-r", help="yours in the room, e.g. \"Backend and the API\"")
    c.add_argument("--passkey-stdin", action="store_true", help="read the passkey from stdin (for scripts)")
    j = rsub.add_parser("join", help="join a room with its ID and passkey (someone in it must be online)",
                        epilog="e.g. rigsby room join alaiy")
    room_arg(j)
    j.add_argument("--responsibilities", "-r", help="yours in the room")
    j.add_argument("--passkey-stdin", action="store_true", help="read the passkey from stdin (for scripts)")
    s = rsub.add_parser("show", help="a room's members, responsibilities, collaboration.md and latest messages",
                        epilog="e.g. rigsby room show alaiy")
    room_arg(s)
    e = rsub.add_parser("edit", help="edit the room's collaboration.md in $EDITOR (its name is fixed)",
                        epilog="e.g. rigsby room edit alaiy, or rigsby room edit alaiy --from notes.md")
    room_arg(e)
    e.add_argument("--from", dest="from_file", metavar="FILE",
                   help="replace collaboration.md's text with this file's ('-' for stdin); the room's file "
                        "is still collaboration.md")
    m = rsub.add_parser("me", help="see or set your responsibilities in a room",
                        epilog='e.g. rigsby room me alaiy "Backend and the API"  (just ROOM shows yours)')
    room_arg(m)
    m.add_argument("responsibilities", nargs="*", metavar="TEXT", help="your responsibilities (leave out to see them)")
    snd = rsub.add_parser("send", help="send a message to the room (everyone, or --to someone)",
                          epilog='e.g. rigsby room send alaiy --to priya "Can you review the login screen?"')
    room_arg(snd)
    snd.add_argument("text", nargs="+", metavar="TEXT", help="the message ('-' reads it from stdin)")
    snd.add_argument("--to", action="append", metavar="WHO",
                     help="a member's name or email; repeat for more (default: everyone). Everyone in the room "
                          "can read every message; --to says who it's for and who is notified")
    ask = rsub.add_parser("ask", help="ask one member's Rigsby to do something (they accept or decline)",
                          epilog='e.g. rigsby room ask alaiy --to priya "Run the staging deploy"')
    room_arg(ask)
    ask.add_argument("--to", required=True, metavar="WHO", help="the member's name or email")
    ask.add_argument("text", nargs="+", metavar="TASK", help="what their Rigsby should do ('-' reads stdin)")
    rsub.add_parser("requests", help="requests for your Rigsby, and yours, with how they went")
    acc = rsub.add_parser("accept", help="accept a request for you: it runs here, with your approvals",
                          epilog="e.g. rigsby room accept 1a2b3c4d")
    acc.add_argument("request", metavar="ID", help="the request's ID (rigsby room requests)")
    acc.add_argument("--yes", action="store_true", help="don't ask before running it")
    dec = rsub.add_parser("decline", help="decline a request for you (they're told)",
                          epilog='e.g. rigsby room decline 1a2b3c4d "Not today"')
    dec.add_argument("request", metavar="ID")
    dec.add_argument("reason", nargs="*", metavar="REASON")
    msg = rsub.add_parser("messages", help="a room's messages", epilog="e.g. rigsby room messages alaiy")
    room_arg(msg)
    msg.add_argument("--last", "-n", type=int, default=20, help="how many of the latest (0: all kept; default 20)")
    lv = rsub.add_parser("leave", help="leave a room (it's kept under previous rooms)", epilog="e.g. rigsby room leave alaiy")
    room_arg(lv)
    lv.add_argument("--yes", action="store_true", help="don't ask")
    p.set_defaults(func=cmd_room, action=None)

    for name, request in (("msg", False), ("ask", True)):
        sp = sub.add_parser(name, help=("message someone through the room you share" if not request else
                                        "ask someone's Rigsby to do something (they accept or decline)"),
                            epilog=(f'e.g. rigsby {name} priya "Lunch at 1?"' if not request else
                                    f'e.g. rigsby {name} priya "Run the staging deploy"'))
        sp.add_argument("who", metavar="WHO", help="their name or email, as in the room")
        sp.add_argument("text", nargs="+", metavar="TEXT" if not request else "TASK", help="'-' reads it from stdin")
        sp.add_argument("--room", metavar="ROOM", help="which room, if you share several with them")
        sp.set_defaults(func=cmd_msg, request=request)
