"""URL triggers: when the browser's current tab matches, offer to run an objective.

Pure logic (no macOS calls), so it is unit-tested. Matching happens on the laptop only.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from rigsby_core import config


# AWS region labels, e.g. "ap-southeast-2.signin.aws.amazon.com" is a regional sign-in page, not an alias.
_REGION = re.compile(r"^[a-z]{2}(-gov|-iso[a-z]?)?-[a-z]+-\d+$")


@dataclass
class Trigger:
    name: str
    hosts: list[str]  # glob patterns, e.g. "*.signin.aws.amazon.com"
    title: str
    question: str
    objective: str  # may contain {account_hint}
    # Host suffixes whose first label names the account, e.g. "<alias>.signin.aws.amazon.com".
    account_suffixes: list[str] = field(default_factory=list)

    def matches(self, host: str) -> bool:
        return any(fnmatch.fnmatch(host, pattern) for pattern in self.hosts)

    def account(self, host: str) -> str | None:
        for suffix in self.account_suffixes:
            if host.endswith("." + suffix):
                label = host[: -len(suffix) - 1].split(".")[-1]
                if label and label not in ("www", "signin", "console") and not _REGION.match(label):
                    return label
        return None

    def objective_for(self, host: str) -> str:
        account = self.account(host)
        hint = f" (the account looks like '{account}')" if account else ""
        return self.objective.format(account_hint=hint).strip()


DEFAULT_TRIGGERS = [
    Trigger(
        name="aws",
        hosts=["signin.aws.amazon.com", "*.signin.aws.amazon.com", "signin.aws", "*.signin.aws", "*.awsapps.com"],
        title="AWS sign-in",
        question="Get your AWS code from Authenticator?",
        objective=(
            "Open Microsoft Authenticator and get the current one-time code for my AWS account{account_hint}. "
            "Report the code exactly as shown, with the account it belongs to."
        ),
        account_suffixes=["signin.aws.amazon.com", "signin.aws", "awsapps.com"],
    ),
]


def triggers_path() -> Path:
    return config.config_dir() / "triggers.json"


def load_triggers() -> list[Trigger]:
    """Built-in triggers plus any in ~/.config/rigsby/triggers.json (same name replaces)."""
    triggers = {t.name: t for t in DEFAULT_TRIGGERS}
    path = triggers_path()
    if path.exists():
        for raw in json.loads(path.read_text()):
            trigger = Trigger(**raw)
            triggers[trigger.name] = trigger
    return list(triggers.values())


@dataclass
class Match:
    trigger: Trigger
    host: str
    url: str

    @property
    def objective(self) -> str:
        return self.trigger.objective_for(self.host)


class TriggerMatcher:
    """Turns a stream of current-tab URLs into one offer per visit.

    A visit lasts while the tab stays on any page of the same trigger, so a redirect between
    sign-in hosts (signin.aws.amazon.com -> ap-southeast-2.signin.aws.amazon.com) is one visit.
    Leaving and coming back (e.g. signing out) is a new visit and gets a new offer.
    """

    def __init__(self, triggers: list[Trigger]):
        self.triggers = triggers
        self._visiting: str | None = None  # name of the trigger whose page is being shown

    def observe(self, url: str | None) -> Match | None:
        host = (urlparse(url).hostname or "").lower() if url else ""
        trigger = next((t for t in self.triggers if host and t.matches(host)), None)
        if trigger is None:
            if url is not None:  # None = browser not in front / unreadable: not a navigation
                self._visiting = None
            return None
        if self._visiting == trigger.name:
            return None  # still on the same visit; already handled
        self._visiting = trigger.name
        return Match(trigger, host, url or "")


_CODE = re.compile(r"(?<!\d)(\d{3}[ -]?\d{3}|\d{8})(?!\d)")


def extract_code(text: str) -> str | None:
    """The one-time code in a result like "Amazon Web Services (me@acme): 482 913"."""
    found = _CODE.findall(text or "")
    return re.sub(r"[ -]", "", found[-1]) if found else None
