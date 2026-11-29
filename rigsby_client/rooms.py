"""Rooms: profiles working together (server/rigsby_server/rooms.py).

A room is an ID and a passkey, chosen by whoever creates it (its owner). Nothing about it is stored on
the server. The server only ever sees the room's *token*, HMAC-SHA256(passkey, "rigsby room v1\\n" + ID),
which laptops present while connected; it lets two profiles exchange a room's data only when both
present the same token, so only people who know the ID and passkey can reach a room. Nobody can
delete a room; anyone can leave it; a temporary room ends at its expiry time.

Where things live, all on the devices:

* Which rooms this profile is in (and was in): `rooms.log` in the profile's memory repository, one JSON
  event per line (create, join, leave). It syncs to all the profile's devices with the memory, and git's
  union merge keeps every device's lines, so it never conflicts.
* Each room: a git repository on every member laptop, config_dir()/rooms/<id>, holding
    collaboration.md     the room's shared notes, synced across every member's devices and merged
                         like memory.md (clean merges automatic; a real conflict opens the editor)
    members/<who>.json   each member's name and responsibilities (each member writes only their own)
    room.json            the owner, when it was created and when a temporary room ends
  The server coordinates syncing between member laptops online at the same time (room.state, room.bundle,
  room.apply), exactly like memory, and stores none of it.

Rigsby's agent sees, for each room this profile is in: the other members, their responsibilities and
collaboration.md (`context_for_prompt`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from rigsby_core import config, crypto, notes
from rigsby_core.channel import RemoteError
from rigsby_client.memory_repo import MemoryConflict, MemoryRepo, MemoryRepoError

LOG = "rooms.log"
COLLAB = "collaboration.md"
ROOM_ID = re.compile(r"^[a-z0-9][a-z0-9-]{2,39}$")
MIN_PASSKEY, MAX_PASSKEY = 8, 128
MAX_RESPONSIBILITIES = 1000
MAX_PROMPT_CHARS = 6000


def token(room_id: str, passkey: str) -> str:
    """What the server sees of a room (it can't recover the passkey from it)."""
    return hmac.new(passkey.encode(), f"rigsby room v1\n{room_id}".encode(), hashlib.sha256).hexdigest()


def clean_room_id(room_id: str) -> str:
    room_id = str(room_id or "").strip().lower()
    if not ROOM_ID.match(room_id):
        raise ValueError("A room ID is 3 to 40 lowercase letters, digits or dashes, e.g. launch-team")
    return room_id


def clean_passkey(passkey: str) -> str:
    passkey = str(passkey or "")
    if not MIN_PASSKEY <= len(passkey) <= MAX_PASSKEY:
        raise ValueError(f"A passkey is {MIN_PASSKEY} to {MAX_PASSKEY} characters")
    return passkey


def rooms_dir() -> Path:
    """The signed-in profile's rooms on this laptop (profile_store.py)."""
    from rigsby_client import profile_store

    return profile_store.data_dir("rooms")


def member_file(email: str) -> str:
    return f"members/{hashlib.sha256(email.encode()).hexdigest()[:16]}.json"


class RoomRepo(MemoryRepo):
    """One room's repository on this laptop."""

    file = COLLAB
    union_files = ()

    def info(self) -> dict[str, Any]:
        try:
            data = json.loads(self.read_file("room.json") or "{}")
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def members(self) -> list[dict[str, Any]]:
        out = []
        folder = self.path / "members"
        for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            try:
                member = json.loads(f.read_text())
            except ValueError:
                continue
            if isinstance(member, dict) and member.get("email"):
                out.append(member)
        return sorted(out, key=lambda m: (bool(m.get("left_at")), str(m.get("name") or m["email"]).lower()))

    def member(self, email: str) -> dict[str, Any] | None:
        return next((m for m in self.members() if m.get("email") == email), None)

    def write_member(self, member: dict[str, Any], message: str) -> None:
        self.commit_files({member_file(member["email"]): json.dumps(member, indent=1, sort_keys=True) + "\n"}, message)


@dataclass
class Room:
    room_id: str
    passkey: str
    joined_at: float
    owner: bool = False
    left_at: float = 0.0
    expires_at: float = 0.0
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def token(self) -> str:
        return token(self.room_id, self.passkey)

    def active(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return not self.left_at and not (self.expires_at and self.expires_at <= now)


def read_log(text: str) -> dict[str, Room]:
    """rooms.log -> each room as of its latest event (a later join after leaving rejoins)."""
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("room") and event.get("event") in ("create", "join", "leave"):
            events.append(event)
    rooms: dict[str, Room] = {}
    for e in sorted(events, key=lambda e: float(e.get("at") or 0)):
        room_id, at = str(e["room"]), float(e.get("at") or 0)
        if e["event"] in ("create", "join"):
            rooms[room_id] = Room(room_id, str(e.get("passkey") or ""), at, owner=e["event"] == "create"
                                  or (room_id in rooms and rooms[room_id].owner),
                                  expires_at=float(e.get("expires_at") or 0))
        elif room_id in rooms:
            rooms[room_id].left_at = at
    return rooms


class Rooms:
    """This laptop's rooms. `memory` is the profile's memory repository (where rooms.log lives); `link`
    reaches the server (rooms.announce, rooms.check, room.sync)."""

    def __init__(self, memory: Callable[[], MemoryRepo], email: str, name: str, directory: Path | None = None):
        self.memory = memory
        self.email = email
        self.name = name
        self.directory = directory or rooms_dir()
        self.link = None
        self.on_conflict: Callable[[str], None] | None = None   # a room's collaboration.md needs the user
        self.on_change: Callable[[], None] | None = None        # something in a room changed (the portal reloads)
        self._lock = threading.RLock()

    # --- the list ------------------------------------------------------------------------------

    def all(self) -> dict[str, Room]:
        rooms = read_log(self.memory().read_file(LOG))
        for room in rooms.values():   # a temporary room's end comes from its owner, in room.json
            ends = float(self.repo(room.room_id).info().get("expires_at") or 0) if self._has_repo(room.room_id) else 0
            room.expires_at = room.expires_at or ends
        return rooms

    def active(self) -> list[Room]:
        return sorted((r for r in self.all().values() if r.active()), key=lambda r: r.room_id)

    def tokens(self) -> list[str]:
        return [r.token for r in self.active()]

    def _has_repo(self, room_id: str) -> bool:
        return (self.directory / room_id / ".git").exists()

    def repo(self, room_id: str) -> RoomRepo:
        return RoomRepo(self.directory / room_id, name=self.name, email=self.email or "rigsby@localhost").ensure()

    def _log(self, event: dict[str, Any], message: str) -> None:
        memory = self.memory()
        text = memory.read_file(LOG)
        if text and not text.endswith("\n"):
            text += "\n"
        memory.commit_files({LOG: text + json.dumps(event, sort_keys=True) + "\n"}, message)

    def _find(self, room_id: str) -> Room:
        room = self.all().get(clean_room_id(room_id))
        if room is None:
            raise ValueError(f"You're not in a room called {room_id}")
        return room

    # --- create, join, leave ----------------------------------------------------------------------

    def create(self, room_id: str, passkey: str, *, hours: float = 0, responsibilities: str = "") -> dict[str, Any]:
        room_id, passkey = clean_room_id(room_id), clean_passkey(passkey)
        with self._lock:
            if room_id in {r.room_id for r in self.active()}:
                raise ValueError(f"You're already in {room_id}")
            if self._online_members(token(room_id, passkey)):
                raise ValueError(f"{room_id} already exists; join it instead")
            now = time.time()
            expires_at = now + hours * 3600 if hours and hours > 0 else 0
            repo = self.repo(room_id)
            repo.commit_files({"room.json": json.dumps({"room": room_id, "owner": self.email, "created_at": now,
                                                        "expires_at": expires_at}, indent=1) + "\n",
                               COLLAB: f"# {room_id}\n\n"}, f"Create room {room_id}")
            repo.write_member(self._me(responsibilities, now), f"{self.name} joins")
            self._log({"event": "create", "room": room_id, "passkey": passkey, "at": now, "expires_at": expires_at},
                      f"Create room {room_id}")
        self._after_change(room_id)
        return self.describe(room_id)

    def join(self, room_id: str, passkey: str, *, responsibilities: str = "") -> dict[str, Any]:
        room_id, passkey = clean_room_id(room_id), clean_passkey(passkey)
        with self._lock:
            if room_id in {r.room_id for r in self.active()}:
                raise ValueError(f"You're already in {room_id}")
            # The server checks the token against the members online: a wrong ID or passkey matches nobody.
            if not self._online_members(token(room_id, passkey)):
                raise ValueError(f"No member of {room_id} is online with that passkey. Check the room ID and "
                                 "passkey, or try again while someone in the room is online.")
            now = time.time()
            repo = self.repo(room_id)
            repo.write_member(self._me(responsibilities, now), f"{self.name} joins")
            self._log({"event": "join", "room": room_id, "passkey": passkey, "at": now}, f"Join room {room_id}")
        self._after_change(room_id)
        return self.describe(room_id)

    def leave(self, room_id: str) -> None:
        with self._lock:
            room = self._find(room_id)
            if room.left_at:
                return
            now = time.time()
            repo = self.repo(room.room_id)
            me = repo.member(self.email) or self._me("", room.joined_at)
            repo.write_member({**me, "left_at": now}, f"{self.name} leaves")
            self._sync_room(room)   # tell the others before this profile stops taking part
            self._log({"event": "leave", "room": room.room_id, "at": now}, f"Leave room {room.room_id}")
        self._after_change(None)

    def set_responsibilities(self, room_id: str, text: str) -> dict[str, Any]:
        room = self._active(room_id)
        repo = self.repo(room.room_id)
        me = repo.member(self.email) or self._me("", room.joined_at)
        repo.write_member({**me, "responsibilities": text.strip()[:MAX_RESPONSIBILITIES], "name": self.name},
                          f"{self.name}'s responsibilities")
        self._after_change(room.room_id)
        return self.describe(room.room_id)

    def save_collaboration(self, room_id: str, text: str, base: str | None) -> dict[str, Any]:
        room = self._active(room_id)
        self.repo(room.room_id).save(text, base, message=f"Edit collaboration.md ({self.name})")
        self._after_change(room.room_id)
        return self.describe(room.room_id)

    def conflict(self, room_id: str):
        return self.repo(self._find(room_id).room_id).conflict()

    def resolve(self, room_id: str, text: str) -> dict[str, Any]:
        room = self._find(room_id)
        self.repo(room.room_id).resolve(text)
        self._after_change(room.room_id)
        return self.describe(room.room_id)

    def _active(self, room_id: str) -> Room:
        room = self._find(room_id)
        if not room.active():
            raise ValueError(f"{room.room_id} has ended or you left it")
        return room

    def _me(self, responsibilities: str, joined_at: float) -> dict[str, Any]:
        return {"email": self.email, "name": self.name, "responsibilities": responsibilities.strip()[:MAX_RESPONSIBILITIES],
                "joined_at": joined_at}

    # --- describing ------------------------------------------------------------------------------

    def describe(self, room_id: str) -> dict[str, Any]:
        room = self._find(room_id)
        repo = self.repo(room.room_id)
        info = repo.info()
        return {"room": room.room_id, "active": room.active(), "owner": info.get("owner") or "",
                "you_own": info.get("owner") == self.email, "created_at": info.get("created_at") or room.joined_at,
                "expires_at": room.expires_at, "joined_at": room.joined_at, "left_at": room.left_at,
                "members": repo.members(), "collaboration": repo.read(), "head": repo.head(),
                "conflict": repo.pending_conflict() is not None, "you": self.email}

    def listing(self) -> dict[str, Any]:
        rooms = sorted(self.all().values(), key=lambda r: (not r.active(), r.room_id))
        out = []
        for room in rooms:
            try:
                out.append(self.describe(room.room_id))
            except (MemoryRepoError, ValueError):
                continue
        return {"current": [r for r in out if r["active"]], "previous": [r for r in out if not r["active"]]}

    def context_for_prompt(self) -> str:
        """The rooms this profile is in, for the agent: members, responsibilities, collaboration.md."""
        parts = []
        for room in self.active():
            try:
                d = self.describe(room.room_id)
            except (MemoryRepoError, ValueError):
                continue
            people = [m for m in d["members"] if not m.get("left_at")]
            lines = [f"Room {d['room']}" + (f" (temporary, ends {time.strftime('%Y-%m-%d %H:%M', time.localtime(d['expires_at']))})"
                                           if d["expires_at"] else "") + ":"]
            for m in people:
                who = "you" if m.get("email") == self.email else f"{m.get('name') or m['email']} <{m['email']}>"
                lines.append(f"- {who}: {m.get('responsibilities') or 'no responsibilities given'}")
            collab = notes.for_prompt(d["collaboration"])
            lines.append("collaboration.md:\n" + (collab or "(empty)"))
            parts.append("\n".join(lines))
        text = "\n\n".join(parts)
        return text if len(text) <= MAX_PROMPT_CHARS else text[:MAX_PROMPT_CHARS] + "\n(rooms truncated)"

    # --- the server -------------------------------------------------------------------------------

    def _request(self, method: str, params: dict[str, Any], timeout: float = 60) -> Any:
        if self.link is None:
            raise ValueError("This laptop isn't connected to the Rigsby server")
        return self.link.request(method, params, timeout=timeout)

    def _online_members(self, room_token: str) -> int:
        try:
            return int((self._request("rooms.check", {"token": room_token}) or {}).get("members_online") or 0)
        except ValueError:
            raise
        except Exception as e:  # noqa: BLE001 - offline or an older server
            raise ValueError(f"Couldn't check the room with the server: {e}") from e

    def announce(self) -> None:
        """Tell the server which rooms this laptop is in (it keeps that in memory while connected)."""
        if self.link is None:
            return
        try:
            self._request("rooms.announce", {"tokens": self.tokens()}, timeout=30)
        except Exception:  # noqa: BLE001 - offline or an older server: the next connect announces
            pass

    def _sync_room(self, room: Room) -> dict[str, Any] | None:
        try:
            return self._request("room.sync", {"token": room.token}, timeout=180)
        except Exception:  # noqa: BLE001
            return None

    def sync_all(self) -> None:
        self.ensure_repos()
        self.announce()
        for room in self.active():
            self._sync_room(room)

    def ensure_repos(self) -> None:
        """Rooms joined on another of this profile's devices: make their repositories here too."""
        for room in self.active():
            if not self._has_repo(room.room_id):
                self.repo(room.room_id)

    def _after_change(self, room_id: str | None) -> None:
        def work() -> None:
            from rigsby_client.memory_sync import announce as sync_memory

            self.announce()
            if self.link is not None:
                sync_memory(self.link)   # rooms.log: the profile's other devices learn about it
            if room_id is not None:
                room = self.all().get(room_id)
                if room is not None and room.active():
                    self._sync_room(room)
            if self.on_change is not None:
                self.on_change()

        threading.Thread(target=work, daemon=True, name="rigsby-rooms").start()

    # --- the server's requests (room sync, and the phone's room screen through the server) -----------

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Any]]:
        return {"room.state": self.h_state, "room.bundle": self.h_bundle, "room.apply": self.h_apply,
                "rooms.list": lambda p: self.listing(), "rooms.act": self.h_act}

    def _by_token(self, room_token: str) -> RoomRepo:
        for room in self.active():
            if hmac.compare_digest(room.token, str(room_token)):
                return self.repo(room.room_id)
        raise RemoteError("not_found", "Not in that room")

    def h_state(self, p: dict[str, Any]) -> dict[str, Any]:
        return self._by_token(p.get("token", "")).state()

    def h_bundle(self, p: dict[str, Any]) -> dict[str, Any]:
        data = self._by_token(p.get("token", "")).bundle([str(c) for c in p.get("exclude") or []])
        return {"bundle": crypto.b64(data) if data else None}

    def h_apply(self, p: dict[str, Any]) -> dict[str, Any]:
        repo = self._by_token(p.get("token", ""))
        try:
            status = repo.apply(crypto.unb64(str(p.get("bundle", ""))))
        except (ValueError, MemoryRepoError) as e:
            raise RemoteError("room", str(e)) from e
        if status == "conflict" and self.on_conflict is not None:
            threading.Thread(target=self.on_conflict, args=(repo.path.name,), daemon=True).start()
        if status in ("fast_forward", "merged", "conflict") and self.on_change is not None:
            self.on_change()
        return {"status": status}

    def h_act(self, p: dict[str, Any]) -> dict[str, Any]:
        """The phone's room actions, passed on by the server: create, join, leave, responsibilities."""
        action = str(p.get("action") or "")
        try:
            if action == "create":
                room = self.create(p.get("room", ""), p.get("passkey", ""), hours=float(p.get("hours") or 0),
                                   responsibilities=str(p.get("responsibilities") or ""))
                return {"ok": True, "message": f"Created {room['room']}. Share its ID and passkey with the others."}
            if action == "join":
                room = self.join(p.get("room", ""), p.get("passkey", ""),
                                 responsibilities=str(p.get("responsibilities") or ""))
                return {"ok": True, "message": f"Joined {room['room']}."}
            if action == "leave":
                self.leave(str(p.get("room") or ""))
                return {"ok": True, "message": f"Left {p.get('room')}."}
            if action == "responsibilities":
                self.set_responsibilities(str(p.get("room") or ""), str(p.get("responsibilities") or ""))
                return {"ok": True, "message": "Saved your responsibilities."}
        except (ValueError, MemoryRepoError, MemoryConflict) as e:
            return {"ok": False, "message": str(e)}
        return {"ok": False, "message": "Unknown room action"}


def attach(link, open_url: Callable[[str], None] | None = None) -> Rooms:
    """The background process (`rigsby start`): this laptop takes part in its profile's rooms over `link`.
    `open_url(room_id)` opens the conflict editor when a room's collaboration.md needs the user."""
    from rigsby_client.memory_sync import open_repo

    email = link.settings.email
    name = getattr(link.settings, "user_name", "") or (email.split("@")[0] if email else "") or "me"
    rooms = Rooms(lambda: open_repo(email), email, name=name)
    if open_url is not None:
        rooms.on_conflict = open_url
    link.take_rooms(rooms)
    return rooms
