"""This device's copy of Rigsby's memory: a git repository holding memory.md.

Every change is a commit. Devices exchange history as git bundles relayed by the server
(server/rigsby_server/sync.py), which never stores them. `apply()` brings in a peer's history:
up to date, fast-forward, a clean three-way merge (a merge commit with both parents), or a
conflict, which is left for the user (`conflict()`, `resolve()`) and never resolved by discarding
either side. Lives in config_dir()/memory. Needs the `git` command.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from rigsby_core import config, notes

FILE = "memory.md"
BRANCH = "main"
PEER_REF = "refs/rigsby/peer"          # the last history received from a peer
CONFLICT_MARK = "rigsby-conflict"      # in .git: the peer commit whose merge conflicted
SYNCED_MARK = "rigsby-synced"          # in .git: when the server last synced this repo (for `rigsby status`)


class MemoryRepoError(Exception):
    pass


class RefusedHistory(MemoryRepoError):
    """A peer's history this repository won't take (rooms.py: renamed files, another room): skipped, not an error."""


class MemoryConflict(Exception):
    """The memory changed since the editor loaded it (an edit based on an older text)."""


@dataclass
class Conflict:
    peer: str
    base: str
    ours: str
    theirs: str
    merged: str  # with conflict markers, as a starting point for the user


def combine_additions(text: str) -> str | None:
    """Resolves diff3 conflict blocks in which both sides only added lines (the common ancestor's part
    is empty): ours, then theirs' lines we don't already have. None if any block is a real conflict."""
    out: list[str] = []
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines):
        if not lines[i].startswith("<<<<<<< "):
            out.append(lines[i])
            i += 1
            continue
        ours, base, theirs, part = [], [], [], "ours"
        i += 1
        while i < len(lines) and not lines[i].startswith(">>>>>>> "):
            line = lines[i]
            if line.startswith("||||||| "):
                part = "base"
            elif line.startswith("=======") and line.strip() == "=======":
                part = "theirs"
            else:
                {"ours": ours, "base": base, "theirs": theirs}[part].append(line)
            i += 1
        if i >= len(lines) or any(line.strip() for line in base):
            return None
        i += 1
        out.extend(ours)
        seen = {line.strip() for line in ours}
        out.extend(line for line in theirs if line.strip() not in seen)
    return "".join(out)


def repo_path() -> Path:
    """The signed-in profile's memory on this laptop (profile_store.py)."""
    from rigsby_client import profile_store

    return profile_store.data_dir("memory")


class MemoryRepo:
    """A git repository holding one text file (`file`) that devices sync, plus any other files it keeps.
    Rooms (rooms.py) use the same class for a room's collaboration.md."""

    _locks: dict[str, threading.RLock] = {}
    file = FILE
    union_files: tuple[str, ...] = ("rooms.log",)   # merged by keeping both sides' lines (git's union driver)

    def __init__(self, path: Path | None = None, *, name: str = "Rigsby", email: str = "rigsby@localhost"):
        self.path = Path(path or repo_path())
        self.name, self.email = name, email
        self.lock = MemoryRepo._locks.setdefault(str(self.path), threading.RLock())
        if shutil.which("git") is None:
            raise MemoryRepoError("Rigsby's memory needs git; install it (e.g. `xcode-select --install`).")

    # --- git ----------------------------------------------------------------------------------

    def _git(self, *args: str, check: bool = True, input: bytes | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": self.name, "GIT_AUTHOR_EMAIL": self.email,
               "GIT_COMMITTER_NAME": self.name, "GIT_COMMITTER_EMAIL": self.email}
        result = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, env=env, input=input)
        if check and result.returncode != 0:
            raise MemoryRepoError(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
        return result

    def _out(self, *args: str) -> str:
        return self._git(*args).stdout.decode().strip()

    def ensure(self) -> "MemoryRepo":
        with self.lock:
            if not (self.path / ".git").exists():
                self.path.mkdir(parents=True, exist_ok=True)
                os.chmod(self.path, 0o700)
                self._git("init", "-q", "-b", BRANCH)
                for key, value in (("commit.gpgsign", "false"), ("core.autocrlf", "false"), ("merge.ff", "true"),
                                   ("merge.conflictStyle", "diff3")):
                    self._git("config", key, value)
            attributes = self.path / ".git" / "info" / "attributes"
            wanted = "".join(f"{name} merge=union\n" for name in self.union_files)
            if wanted and (not attributes.exists() or attributes.read_text() != wanted):
                attributes.parent.mkdir(parents=True, exist_ok=True)
                attributes.write_text(wanted)
            return self

    # --- reading -------------------------------------------------------------------------------

    def head(self) -> str | None:
        self.ensure()
        result = self._git("rev-parse", "-q", "--verify", "HEAD^{commit}", check=False)
        return result.stdout.decode().strip() or None

    def commits(self) -> list[str]:
        """Every commit this repository has (what a peer need not send)."""
        if self.head() is None and self._git("rev-parse", "-q", "--verify", PEER_REF, check=False).returncode:
            return []
        return self._out("rev-list", "--all").split()

    def read(self) -> str:
        self.ensure()
        f = self.path / self.file
        return f.read_text() if f.exists() else ""

    def notes(self) -> list[str]:
        return notes.notes(self.read())

    def last_changed(self) -> float | None:
        """When the memory last changed (its newest commit), as a Unix time; None before the first note."""
        if self.head() is None:
            return None
        return float(self._out("log", "-1", "--format=%ct"))

    def mark_synced(self) -> None:
        if self._git_dir().exists():
            (self._git_dir() / SYNCED_MARK).write_text(str(time.time()))

    def last_synced(self) -> float | None:
        try:
            return float((self._git_dir() / SYNCED_MARK).read_text())
        except (OSError, ValueError):
            return None

    # --- changing ------------------------------------------------------------------------------

    def commit(self, text: str, message: str) -> str | None:
        """Makes `text` the memory, as a commit; no commit when nothing changed. Returns the head."""
        with self.lock:
            self.ensure()
            if self.pending_conflict():
                raise MemoryRepoError("Resolve the memory conflict first (rigsby memory resolve).")
            (self.path / self.file).write_text(notes.normalized(text))
            self._git("add", self.file)
            if self.head() is not None and self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
                return self.head()
            if self.head() is None and not text.strip():
                return None
            self._git("commit", "-q", "-m", message)
            return self.head()

    def read_file(self, name: str) -> str:
        self.ensure()
        f = self.path / name
        return f.read_text() if f.is_file() else ""

    def commit_files(self, files: dict[str, str | None], message: str) -> str | None:
        """Writes (or, for None, deletes) other files of the repository as one commit; no commit if nothing
        changed. Returns the head."""
        with self.lock:
            self.ensure()
            if self.pending_conflict():
                raise MemoryRepoError("Resolve the conflict first.")
            for name, text in files.items():
                f = self.path / name
                if text is None:
                    f.unlink(missing_ok=True)
                else:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(text)
            self._git("add", "-A", "--", *files)
            if self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
                return self.head()
            self._git("commit", "-q", "-m", message)
            return self.head()

    def save(self, text: str, base: str | None, message: str = "Edit memory") -> str | None:
        """An edit from an editor that loaded `base`: refused if the memory changed since."""
        with self.lock:
            if base is not None and notes.normalized(base) != self.read():
                raise MemoryConflict("The memory changed since you opened it; reload to see the new version.")
            return self.commit(text, message)

    def add_note(self, note: str) -> str:
        with self.lock:
            note = notes.clean_note(note)
            self.commit(notes.with_note(self.read(), note), f"Remember: {note[:60]}")
            return note

    def forget(self, number: int) -> str:
        with self.lock:
            text, removed = notes.without_note(self.read(), number)
            self.commit(text, f"Forget: {removed[:60]}")
            return removed

    def commit_hand_edits(self) -> None:
        """memory.md edited by hand (outside Rigsby): commit it before syncing."""
        with self.lock:
            if self.pending_conflict():
                return
            if self.head() is None:
                # Notes written into memory.md before Rigsby ever committed (the first edit by hand).
                if self.read().strip():
                    self.commit(self.read(), "Edit memory by hand")
            elif self._git("status", "--porcelain", "--", self.file).stdout.strip():
                self.commit(self.read(), "Edit memory by hand")

    # --- syncing ---------------------------------------------------------------------------------

    def bundle(self, exclude: list[str]) -> bytes | None:
        """A git bundle of our history minus the commits the peer already has (None: nothing to send)."""
        with self.lock:
            self.commit_hand_edits()
            if self.head() is None:
                return None
            ours = set(self.commits())
            have = [c for c in exclude if c in ours]
            if self.head() in have:
                return None
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "memory.bundle"
                self._git("bundle", "create", "-q", str(out), BRANCH, *(f"^{c}" for c in have))
                return out.read_bytes()

    def apply(self, bundle: bytes) -> str:
        """Brings in a peer's history: "up_to_date", "fast_forward", "merged" or "conflict"."""
        with self.lock:
            self.ensure()
            self.commit_hand_edits()
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "peer.bundle"
                path.write_bytes(bundle)
                if self._git("bundle", "verify", "-q", str(path), check=False).returncode:
                    raise MemoryRepoError("The peer's history does not fit this repository.")
                self._git("fetch", "-q", str(path), f"+{BRANCH}:{PEER_REF}")
            peer = self._out("rev-parse", PEER_REF)
            try:
                self.check_peer(peer)
            except MemoryRepoError:
                self._git("update-ref", "-d", PEER_REF, check=False)
                raise
            head = self.head()
            if head is None:
                self._git("reset", "-q", "--hard", peer)
                return "fast_forward"
            if self._is_ancestor(peer, head):
                return "up_to_date"
            if self._is_ancestor(head, peer):
                self._git("merge", "-q", "--ff-only", peer)
                return "fast_forward"
            # Unrelated histories happen when a new device took notes before its first sync.
            merged = self._git("merge", "-q", "--no-ff", "--no-edit", "--allow-unrelated-histories",
                               "-m", "Merge memory from another device", peer, check=False)
            if merged.returncode == 0:
                return "merged"
            unmerged = self._out("diff", "--name-only", "--diff-filter=U").split()
            combined = combine_additions((self.path / self.file).read_text()) if unmerged == [self.file] else None
            if combined is not None:
                # Both sides only added notes at the same place (the usual case): keep both.
                (self.path / self.file).write_text(combined)
                self._git("add", self.file)
                self._git("commit", "-q", "--no-edit", "-m", "Merge memory from another device")
                return "merged"
            self._git("merge", "--abort", check=False)
            (self._git_dir() / CONFLICT_MARK).write_text(peer)
            return "conflict"

    def check_peer(self, peer: str) -> None:
        """Raise MemoryRepoError to refuse a peer's history before anything is merged (rooms.py)."""

    def _is_ancestor(self, a: str, b: str) -> bool:
        return self._git("merge-base", "--is-ancestor", a, b, check=False).returncode == 0

    def _git_dir(self) -> Path:
        return self.path / ".git"

    # --- conflicts --------------------------------------------------------------------------------

    def pending_conflict(self) -> str | None:
        mark = self._git_dir() / CONFLICT_MARK
        return mark.read_text().strip() if mark.exists() else None

    def conflict(self) -> Conflict | None:
        with self.lock:
            peer = self.pending_conflict()
            if peer is None:
                return None
            base_id = self._git("merge-base", "HEAD", peer, check=False).stdout.decode().strip()
            ours, theirs = self._show("HEAD"), self._show(peer)
            base = self._show(base_id) if base_id else ""
            with tempfile.TemporaryDirectory() as tmp:
                files = []
                for label, text in (("ours", ours), ("base", base), ("theirs", theirs)):
                    f = Path(tmp) / label
                    f.write_text(text)
                    files.append(str(f))
                merged = subprocess.run(["git", "merge-file", "-p", "--diff3", "-L", "this device", "-L", "common",
                                         "-L", "other device", *files], capture_output=True).stdout.decode()
            return Conflict(peer, base, ours, theirs, merged)

    def _show(self, rev: str) -> str:
        result = self._git("show", f"{rev}:{self.file}", check=False)
        return result.stdout.decode() if result.returncode == 0 else ""

    def resolve(self, text: str) -> str:
        """Commits the user's resolution as a merge of both histories (both parents kept)."""
        with self.lock:
            peer = self.pending_conflict()
            if peer is None:
                raise MemoryRepoError("There is no memory conflict to resolve.")
            self._git("merge", "-q", "--no-ff", "--no-commit", "--allow-unrelated-histories", peer, check=False)
            (self.path / self.file).write_text(notes.normalized(text))
            self._git("add", self.file)
            self._git("commit", "-q", "--no-edit", "-m", "Resolve memory conflict")
            parents = self._out("rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
            if peer not in parents:
                raise MemoryRepoError("The resolution did not record the other device's history.")
            (self._git_dir() / CONFLICT_MARK).unlink()
            return self.head() or ""

    def state(self) -> dict:
        with self.lock:
            self.commit_hand_edits()
            return {"head": self.head(), "commits": self.commits(), "conflict": self.pending_conflict() is not None}
