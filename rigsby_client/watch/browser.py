"""Reads the current browser tab's URL (macOS), only while a supported browser is in front.

Uses JavaScript for Automation via `osascript`, run off the main thread. The browser is addressed
by the frontmost app's process id, not its bundle id: with several processes sharing a bundle id
(e.g. headless Chrome left running by a script), a bundle id can reach one with no windows. The first read per browser makes
macOS ask "… wants to control <browser>" (Automation permission).
"""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Callable

# bundle id -> JXA expression (on the app) for the front tab's URL
BROWSERS = {
    "com.google.Chrome": "windows[0].activeTab.url()",
    "com.google.Chrome.beta": "windows[0].activeTab.url()",
    "com.google.Chrome.canary": "windows[0].activeTab.url()",
    "org.chromium.Chromium": "windows[0].activeTab.url()",
    "com.brave.Browser": "windows[0].activeTab.url()",
    "com.microsoft.edgemac": "windows[0].activeTab.url()",
    "com.vivaldi.Vivaldi": "windows[0].activeTab.url()",
    "company.thebrowser.Browser": "windows[0].activeTab.url()",  # Arc
    "com.apple.Safari": "documents[0].url()",
    "com.apple.SafariTechnologyPreview": "documents[0].url()",
}


def frontmost_app() -> tuple[str | None, int | None]:
    """(bundle id, pid) of the frontmost app."""
    from AppKit import NSWorkspace

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None or not app.bundleIdentifier():
        return None, None
    return str(app.bundleIdentifier()), int(app.processIdentifier())


class BrowserWatcher:
    """Polls the front browser tab and calls `on_url(url)` from a background thread."""

    def __init__(self, on_url: Callable[[str | None], None], interval: float = 2.0,
                 wanted: Callable[[], bool] = lambda: True, log: Callable[[str], None] = print):
        self.on_url = on_url
        self.wanted = wanted  # False: don't read the browser now
        self.interval = interval
        self.log = log
        self._stop = threading.Event()
        self._denied: set[str] = set()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="rigsby-browser-watch", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        last_error = ""
        while not self._stop.wait(self.interval):
            try:
                self.poll()
            except Exception as e:  # noqa: BLE001 - never let the watcher die
                if str(e) != last_error:  # once, not every poll
                    self.log(f"Browser watch error: {e}")
                last_error = str(e)

    def poll(self) -> None:
        if self.wanted():
            self.on_url(self.current_url())

    def current_url(self) -> str | None:
        bundle, pid = frontmost_app()
        if bundle not in BROWSERS or bundle in self._denied or pid is None:
            return None
        script = f"Application({pid}).{BROWSERS[bundle]}"
        try:
            result = subprocess.run(["osascript", "-l", "JavaScript", "-e", script],
                                    capture_output=True, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            return None  # e.g. waiting on the Automation permission dialog
        if result.returncode != 0:
            if "-1743" in result.stderr:  # not authorized to send Apple events
                self._denied.add(bundle)
                self.log(
                    f"Rigsby can't read {bundle}'s URL. Allow it in System Settings → Privacy & Security → "
                    "Automation (your terminal app → the browser), then `rigsby stop` and `rigsby start`."
                )
            return None
        url = result.stdout.strip()
        return url or None
