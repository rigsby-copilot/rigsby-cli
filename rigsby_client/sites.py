"""Sites you named: "remember this site as grafana" keeps the front browser tab's link in memory.md as

    - Site: grafana is https://grafana.example.com/d/1

and "open grafana" opens it in this laptop's default browser. Both are done here, without a model, the phone
or the server. A command is taken only if it is nothing but that (so "fix the bug in grafana" still goes to
the agent). Only http(s) links are kept or opened, and link parts that look like credentials are left out,
because memory.md goes to your other devices and, on runs, to Claude.
"""

from __future__ import annotations

import re
import threading
import webbrowser
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from rigsby_core import notes

MAX_NAME = 60
_NOTE = re.compile(r"^site:\s*(?P<name>.+)\s+is\s+(?P<url>https?://\S+)$", re.IGNORECASE)
_REMEMBER = re.compile(
    r"^(?:please\s+)?(?:remember|save|bookmark|note)\s+"
    r"(?:(?:this|the\s+current|current)\s+(?:web\s*)?(?:site|page|tab|link|url)|(?P<url>https?://\S+))\s+as\s+(?P<name>.+)$",
    re.IGNORECASE | re.DOTALL)
_IN_MEMORY = re.compile(r"\s+(?:in|into|to)\s+(?:the\s+|my\s+|your\s+)?memory(?:\.md|\s+dot\s+md)?$", re.IGNORECASE)
_ASK = re.compile(
    r"^(?:(?:hey|ok|please|can you|could you|will you|i want to|i want you to|i need to)\s+)*"
    r"(?:(?:open|launch|visit|go to|show me|show|take me to|bring up|pull up|get me|give me|what is|what's|whats|"
    r"where is|where's|wheres)(?:\s+up)?)\s+(?P<name>.+)$", re.IGNORECASE)
_TAIL = re.compile(
    r"\s+(?:please|now|for me|again|up|in (?:the|my|a) browser|(?:web\s*)?site|(?:web\s*)?page|link|url|tab)$", re.IGNORECASE)
_SECRET = re.compile(r"token|secret|passw|passcode|api_?key|^key$|^sig$|signature|^code$|^auth|session|credential|jwt|^sid$|^state$", re.IGNORECASE)


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str


def _key(name: str) -> str:
    """Names compare without case, spaces or punctuation ("Graf ana." heard for "grafana")."""
    return re.sub(r"[\W_]+", "", name.lower())


def saved(text: str) -> dict[str, tuple[str, str]]:
    """{key: (name, url)} from memory.md; the last note for a name wins."""
    found = {}
    for note in notes.notes(text):
        if (m := _NOTE.match(note)) and _key(m["name"]):
            found[_key(m["name"])] = (m["name"].strip(), m["url"])
    return found


def _clean_name(name: str) -> str:
    return " ".join(_IN_MEMORY.sub("", name.strip().rstrip(".!?")).split()).strip(" \"'“”.!?<>")


def remember_request(objective: str) -> tuple[str, str | None] | None:
    """(name, link or None for the front tab) if the command asks to remember a site."""
    match = _REMEMBER.match(objective.strip())
    if match is None:
        return None
    name = _clean_name(match["name"])
    return (name, match["url"]) if _key(name) else None


def asked_for(objective: str, sites: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    """The saved site the command asks for (or just names), if that is all it says."""
    text = " ".join(objective.split()).strip(" .!?")
    match = _ASK.match(text)
    name = match["name"] if match else text
    while True:
        for candidate in (name, re.sub(r"^(?:the|my|our)\s+", "", name, flags=re.IGNORECASE)):
            if (site := sites.get(_key(candidate))) is not None:
                return site
        shorter = _TAIL.sub("", name)
        if shorter == name:
            return None
        name = shorter


def safe_link(url: str) -> tuple[str, bool]:
    """(the link to keep, whether something that looked like a credential was left out)."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", url.strip()):
        raise ValueError("Only web links (http or https) can be remembered.")
    host = parts.netloc.rpartition("@")[2]
    query = "&".join(p for p in parts.query.split("&") if p and not _SECRET.search(p.split("=")[0]))
    secret_fragment = any("=" in p and _SECRET.search(p.split("=")[0].rpartition("?")[2])
                          for p in re.split(r"[&?]", parts.fragment))
    kept = urlunsplit((parts.scheme, host, parts.path, query, "" if secret_fragment else parts.fragment))
    return kept, host != parts.netloc or query != parts.query or secret_fragment


def remember(repo, name: str, url: str) -> Outcome:
    if len(name) > MAX_NAME:
        return Outcome(False, f"That name is too long (up to {MAX_NAME} characters).")
    try:
        link, trimmed = safe_link(url)
    except ValueError as e:
        return Outcome(False, str(e))
    note = f"Site: {name} is {link}"
    if len(note) > notes.MAX_NOTE_CHARS:
        return Outcome(False, "That link is too long to keep as a note.")
    with repo.lock:
        text = repo.read()
        replaced = _key(name) in saved(text)
        lines = [line for line in text.splitlines() if not (
            (found := notes.notes(line)) and (m := _NOTE.match(found[0])) and _key(m["name"]) == _key(name))]
        repo.commit(notes.with_note(notes.normalized("\n".join(lines)), note), f"Remember: {note[:60]}")
    message = f"{'Updated' if replaced else 'Remembered'} {name}: {link}"
    return Outcome(True, message + ("\n(left out a part of the link that looked like a credential)" if trimmed else ""))


def handle(objective: str, repo_factory: Callable, *, current_url: Callable[[], str | None] | None = None,
           on_saved: Callable[[], object] | None = None,
           open_url: Callable[[str], object] = webbrowser.open) -> Outcome | None:
    """Does a site command, or returns None for the agent to take it."""
    request = remember_request(objective)
    if request is not None:
        name, url = request
        if url is None:
            url = current_url() if current_url is not None else None
            if not url:
                return Outcome(False, f"I couldn't read the site. Bring its browser tab to the front and try again, "
                                      f"or say: remember https://… as {name}")
        outcome = remember(repo_factory(), name, url)
        if outcome.ok and on_saved is not None:
            on_saved()
        return outcome
    site = asked_for(objective, saved(repo_factory().read()))
    if site is None:
        return None
    opened = open_url(site[1])
    return Outcome(opened is not False, f"Opened {site[0]}: {site[1]}" if opened is not False
                   else f"Couldn't open the browser. {site[0]} is {site[1]}")


def for_listener(link, objective: str, source: str, current_url: Callable[[], str | None] | None = None) -> Outcome | None:
    """`handle` for the background app; trouble here leaves the command to the agent."""
    if source not in ("voice", "typed", "portal"):  # only what the user just said or typed
        return None
    from rigsby_client.memory_sync import announce, open_repo

    try:
        return handle(objective, lambda: open_repo(link.settings.email), current_url=current_url,
                      on_saved=lambda: threading.Thread(target=announce, args=(link,), daemon=True,
                                                         name="rigsby-site-sync").start())
    except Exception as e:  # noqa: BLE001
        print(f"! Sites in memory: {type(e).__name__}: {e}")
        return Outcome(False, f"Couldn't save it: {e}") if remember_request(objective) else None
