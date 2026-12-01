"""Browser rules: notes in memory.md that say which sites to offer help on, and what to offer.

    - If the site opened is signin.aws.amazon.com, *.awsapps.com, then prompt to open Microsoft Authenticator

A rule is one note that starts with "if", "when" or "whenever", names at least one site, and goes on with
"prompt", "ask" or "offer" ("me") "to" do something. Any other note is ignored here. Pure logic (no macOS
calls) and no model: reading and matching happen on the laptop only.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from rigsby_core import notes

_RULE = re.compile(
    r"^(?:if|when|whenever)\b(?P<when>.+?)(?<=[\s,])(?:prompt|ask|offer)(?:\s+me)?\s+to\s+(?P<action>\S.*)$",
    re.IGNORECASE)
_SITE = re.compile(
    r"(?<![\w@.*/-])(?:https?://)?"
    r"(?P<host>(?:\*\.)?(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+|localhost)"
    r"(?::(?P<port>\d{1,5}))?(?P<path>/[^\s,;<>()\"'`|]*)?(?![\w@])",
    re.IGNORECASE)


@dataclass(frozen=True)
class Site:
    """A host with its subdomains ("*.host": only its subdomains), optionally a port and the start of a path,
    where * stands for anything, slashes too ("github.com/*/settings/access": of any owner/repo)."""
    host: str
    path: str = ""
    port: int | None = None
    subdomains_only: bool = False

    def matches(self, host: str, path: str, port: int | None) -> bool:
        below = host.endswith("." + self.host)
        if not (below or (host == self.host and not self.subdomains_only)):
            return False
        if self.port is not None and port != self.port:
            return False
        return not self.path or _path_matches(self.path, path)


def _path_matches(pattern: str, path: str) -> bool:
    """Each * takes as little as fits, at least one character, left to right: no address can make this slow."""
    path += "/"   # so that the end of the address counts as the end of a path segment
    first, *rest = (re.sub(r"\*+", "*", pattern) + "/").split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    for part in rest:
        found = path.find(part, at + 1)
        if found < 0:
            return False
        at = found + len(part)
    return True


@dataclass(frozen=True)
class Rule:
    sites: tuple[Site, ...]
    action: str  # "open Microsoft Authenticator"

    @property
    def question(self) -> str:
        return f"{self.action[0].upper()}{self.action[1:]}?"

    def matches(self, host: str, path: str, port: int | None) -> bool:
        return any(site.matches(host, path, port) for site in self.sites)


def _sites(text: str) -> tuple[Site, ...]:
    found = []
    for match in _SITE.finditer(text):
        host = match["host"].lower()
        path = re.split(r"[?#]", match["path"] or "")[0].rstrip("/.*:!")
        found.append(Site(host.removeprefix("*."), path, int(match["port"]) if match["port"] else None,
                          host.startswith("*.")))
    return tuple(dict.fromkeys(found))


def parse_rule(note: str) -> Rule | None:
    """The browser rule in a note, or None if the note isn't one."""
    match = _RULE.match(note.strip().strip("\"'“”").strip())
    if match is None:
        return None
    action = " ".join(match["action"].split()).rstrip(".!?\"'” ")
    sites = _sites(match["when"])
    return Rule(sites, action) if sites and action else None


def parse_rules(memory: str) -> list[Rule]:
    return [rule for note in notes.notes(memory) if (rule := parse_rule(note))]


@dataclass(frozen=True)
class Match:
    rule: Rule
    host: str

    @property
    def objective(self) -> str:
        # Only the host goes with it: the rest of the address can hold private tokens.
        return f"{self.rule.question[:-1]}. (The browser on my laptop is on {self.host}.)"


class RuleMatcher:
    """Turns a stream of current-tab URLs into one offer per visit.

    A visit lasts while the tab stays on any page of the same rule, so a redirect between sign-in hosts is
    one visit. Leaving and coming back (e.g. signing out) is a new visit and gets a new offer.
    """

    def __init__(self, rules: list[Rule] | None = None):
        self.rules = rules or []
        self._visiting: Rule | None = None

    def observe(self, url: str | None) -> Match | None:
        if url is None:  # browser not in front, or unreadable: not a navigation
            return None
        try:
            parts = urlsplit(url)
            host, port = (parts.hostname or "").lower().rstrip("."), parts.port
        except ValueError:
            host, port = "", None
        if not host or parts.scheme not in ("http", "https"):
            self._visiting = None
            return None
        rule = next((r for r in self.rules if r.matches(host, parts.path, port)), None)
        new_visit = rule is not None and rule != self._visiting
        self._visiting = rule
        return Match(rule, host) if rule is not None and new_visit else None


class MemoryRules:
    """The rules in memory.md, read again when the file changes (an edit, a sync, another profile)."""

    def __init__(self, path: Callable[[], Path], log: Callable[[str], None] = print):
        self._path, self._log = path, log
        self._seen: object = ()
        self.rules: list[Rule] = []

    def current(self) -> list[Rule]:
        path = self._path()
        try:
            stat = os.stat(path)
            seen: object = (str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino)
        except FileNotFoundError:
            seen = (str(path), None)
        if seen == self._seen:
            return self.rules
        rules = parse_rules(path.read_text(encoding="utf-8", errors="replace")) if seen[1] is not None else []
        if rules != self.rules or self._seen == ():
            hosts = ", ".join(dict.fromkeys(s.host for r in rules for s in r.sites))
            self._log(f"Watching the browser for: {hosts} (from memory.md; --no-watch to turn off)" if rules
                      else "No browser rules in memory.md, so the browser isn't watched")
        self._seen, self.rules = seen, rules
        return rules


_CODE = re.compile(r"(?<!\d)(\d{3}[ -]?\d{3}|\d{8})(?!\d)")


def extract_code(text: str) -> str | None:
    """The one-time code in a result like "Amazon Web Services (me@acme): 482 913"."""
    found = _CODE.findall(text or "")
    return re.sub(r"[ -]", "", found[-1]) if found else None
