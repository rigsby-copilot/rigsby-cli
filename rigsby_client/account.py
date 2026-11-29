"""When the server signs this laptop out (its email is no longer allowed: the allowlist was turned on).

Like `rigsby signout`, except the server has already forgotten the key: this laptop deletes its key
and its Slack, GitHub and Atlas keys, keeps its memory, rooms and jobs (profile_store.py, for that
email only), tells the user, and the background process stops.
"""

from __future__ import annotations

import subprocess
import sys

from rigsby_client import connector_keys


def signed_out_by_server(reason: str, email: str = "") -> None:
    from rigsby_client.server_link import forget_settings

    forget_settings()
    connector_keys.forget()
    kept = f" Your memory, rooms and jobs stay on this laptop for {email}." if email else ""
    message = (reason or "The Rigsby server signed this laptop out.") + kept
    print(f"! Signed out by the server: {message}", flush=True)
    notify("Rigsby signed you out", message)


def notify(title: str, message: str) -> None:
    """A desktop notification (macOS); quietly nothing elsewhere."""
    if sys.platform != "darwin":
        return
    script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
              "-e", "end run"]
    try:
        subprocess.run(["osascript", *script, title, message[:240]], timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
