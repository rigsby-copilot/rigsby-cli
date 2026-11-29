"""Each profile's data on this laptop, kept apart: its memory, rooms, Claude Code jobs and run history.

    config_dir()/profiles/<sha256(email)[:16]>/   owner.json {"email"}, memory/, rooms/, jobs/, runs/
    config_dir()/profiles/local/                   while this laptop isn't signed in

The signed-in email (server.json) picks the folder. Signing out keeps it as a backup, untouched. A
different email signing in starts with empty folders of its own. The same email signing in again
picks its folder up, and `rigsby setup` then syncs it with that profile's other devices.

owner.json is the backstop: a folder whose owner.json names another email is never used.

Folders from before profiles were kept apart (config_dir()/memory, rooms, jobs) are moved into the
signed-in profile's folder the first time they're needed. If nobody is signed in then, they're moved
to profiles/unclaimed-<time>/ and kept as a backup, never given to whoever signs in next.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from pathlib import Path

from rigsby_core import config

KINDS = ("memory", "rooms", "jobs", "runs")
LOCAL = "local"
_lock = threading.Lock()


class ProfileMismatch(RuntimeError):
    pass


def slug(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]


def profiles_dir() -> Path:
    return config.config_dir() / "profiles"


def active_email() -> str:
    from rigsby_client.server_link import load_settings

    settings = load_settings()
    return (settings.email or "").strip().lower() if settings is not None else ""


def root(email: str | None = None) -> Path:
    """The folder of `email` (default: whoever is signed in), created on first use."""
    email = active_email() if email is None else email.strip().lower()
    path = profiles_dir() / (slug(email) if email else LOCAL)
    owner = path / "owner.json"
    with _lock:
        _migrate(email)
        if owner.exists():
            try:
                recorded = str(json.loads(owner.read_text()).get("email") or "")
            except (OSError, ValueError, AttributeError):
                recorded = None
            if recorded != email:
                raise ProfileMismatch(f"{path} belongs to another profile; Rigsby won't use it for {email or 'this laptop'}")
        else:
            path.mkdir(parents=True, exist_ok=True)
            os.chmod(path, 0o700)
            owner.write_text(json.dumps({"email": email, "created_at": time.time()}))
    return path


def data_dir(kind: str, email: str | None = None) -> Path:
    assert kind in KINDS
    return root(email) / kind


def saved(email: str) -> bool:
    """Whether this laptop keeps data for `email` from an earlier sign-in."""
    path = profiles_dir() / slug(email)
    return any((path / kind).exists() and any((path / kind).iterdir()) for kind in KINDS)


def _migrate(email: str) -> None:
    legacy = [config.config_dir() / kind for kind in KINDS if (config.config_dir() / kind).exists()]
    if not legacy:
        return
    target = profiles_dir() / (slug(email) if email else f"unclaimed-{time.strftime('%Y%m%d-%H%M%S')}")
    target.mkdir(parents=True, exist_ok=True)
    os.chmod(target, 0o700)
    if email and not (target / "owner.json").exists():
        (target / "owner.json").write_text(json.dumps({"email": email, "created_at": time.time()}))
    for old in legacy:
        if (target / old.name).exists():   # already has its own: keep the old one beside it
            shutil.move(str(old), str(target / f"{old.name}-before-profiles"))
        else:
            shutil.move(str(old), str(target / old.name))
