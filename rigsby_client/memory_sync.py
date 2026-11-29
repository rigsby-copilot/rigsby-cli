"""The laptop's side of memory sync: answers the server's requests about this device's memory repo.

    memory.read                -> {text}                  the agent reads the memory for a run
    memory.append {note}       -> {note}                  the agent's `remember` (committed here)
    sync.state                 -> {head, commits, conflict}
    sync.bundle {exclude}      -> {bundle | None}         our history minus what the peer has
    sync.apply {bundle}        -> {status}                up_to_date | fast_forward | merged | conflict
    sync.seed {text}           -> {head}                  the server's old memory.md, handed over once

After a local change (CLI, portal, a resolved conflict) the device asks the server to sync with
`sync.announce`; the server coordinates (server/rigsby_server/sync.py) and stores nothing.
"""

from __future__ import annotations

import logging
import platform
import threading
from typing import Any, Callable

from rigsby_core import crypto, notes
from rigsby_core.channel import RemoteError
from rigsby_client.memory_repo import MemoryRepo, MemoryRepoError

log = logging.getLogger("rigsby.memory")

SYNC_TIMEOUT_S = 180.0


def device_name() -> str:
    return (platform.node().split(".")[0] or "laptop") + " (Rigsby)"


def open_repo(email: str = "") -> MemoryRepo:
    return MemoryRepo(name=device_name(), email=email or "rigsby@localhost").ensure()


class MemoryHandlers:
    """Channel handlers for one connection. `on_conflict` is called when a merge needs the user."""

    def __init__(self, repo_factory: Callable[[], MemoryRepo], on_conflict: Callable[[], None] | None = None,
                 rooms=None):
        self.repo_factory = repo_factory
        self.on_conflict = on_conflict
        self.rooms = rooms  # rooms.Rooms: their notes go with the memory to the agent; rooms.log comes with it

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Any]]:
        return {"memory.read": self.read, "memory.append": self.append, "sync.state": self.state,
                "sync.bundle": self.bundle, "sync.apply": self.apply, "sync.seed": self.seed}

    def _repo(self) -> MemoryRepo:
        try:
            return self.repo_factory()
        except MemoryRepoError as e:
            raise RemoteError("memory", str(e)) from e

    def read(self, p: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"text": self._repo().read()}
        if self.rooms is not None:
            try:
                out["rooms"] = self.rooms.context_for_prompt()
            except Exception:  # noqa: BLE001 - the memory still goes to the agent
                out["rooms"] = ""
        return out

    def append(self, p: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"note": self._repo().add_note(str(p.get("note", "")))}
        except (ValueError, MemoryRepoError) as e:
            raise RemoteError("memory", str(e)) from e

    def state(self, p: dict[str, Any]) -> dict[str, Any]:
        repo = self._repo()
        state = repo.state()
        repo.mark_synced()  # the server compares every device's state when it syncs
        return state

    def bundle(self, p: dict[str, Any]) -> dict[str, Any]:
        data = self._repo().bundle([str(c) for c in p.get("exclude") or []])
        return {"bundle": crypto.b64(data) if data else None}

    def apply(self, p: dict[str, Any]) -> dict[str, Any]:
        try:
            repo = self._repo()
            status = repo.apply(crypto.unb64(str(p.get("bundle", ""))))
            repo.mark_synced()
        except (ValueError, MemoryRepoError) as e:
            raise RemoteError("memory", str(e)) from e
        if status == "conflict" and self.on_conflict is not None:
            threading.Thread(target=self.on_conflict, daemon=True, name="rigsby-memory-conflict").start()
        if status in ("fast_forward", "merged") and self.rooms is not None:
            # rooms.log may say this profile joined or left a room on another device
            threading.Thread(target=self.rooms.sync_all, daemon=True, name="rigsby-rooms-sync").start()
        return {"status": status}

    def seed(self, p: dict[str, Any]) -> dict[str, Any]:
        """The server's old memory.md: adopt it, or add the notes from it that we don't have yet."""
        repo = self._repo()
        text = notes.normalized(str(p.get("text", "")))
        current = repo.read()
        if not current.strip():
            head = repo.commit(text, "Memory from the Rigsby server")
        else:
            have = {line.strip() for line in current.splitlines()}
            extra = [line for line in text.splitlines() if line.strip() and line.strip() not in have]
            head = repo.commit(current + "".join(f"{line}\n" for line in extra), "Notes from the Rigsby server") \
                if extra else repo.head()
        return {"head": head}


def announce(link) -> dict[str, Any] | None:
    """Ask the server to sync the devices now (returns when it is done); None if it can't."""
    try:
        return link.request("sync.announce", {}, timeout=SYNC_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 - offline or an older server: the next connect syncs
        log.info("Memory not synced now: %s", e)
        return None
