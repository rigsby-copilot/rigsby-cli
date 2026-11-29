"""This profile's Slack, GitHub and Atlas keys, kept on this laptop and nowhere else.

The server holds no one's keys. When a run starts, it asks the profile's laptops for them
(`connectors.get`), uses them for that run only, and keeps them in memory. Any laptop of the profile
that has a key set can lend it, so set each one on at least one laptop that is usually online.

Stored in config_dir()/connectors.json (0600); `rigsby slack|github|atlas` change it, and
`rigsby signout` deletes it with the laptop's key. The shapes are in rigsby_core/connectors.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from rigsby_core import config
from rigsby_core.connectors import (MAX_WEBHOOKS, slack_name, valid_atlas_url, valid_slack_name,
                                    valid_slack_webhook, valid_token)
from rigsby_core.models.action import _REPO

KINDS = ("slack", "github", "atlas")


class KeysError(ValueError):
    """A key that can't be saved: the message says why."""


def path() -> Path:
    return config.config_dir() / "connectors.json"


def load() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in KINDS and isinstance(v, dict)} if isinstance(data, dict) else {}


def _save(data: dict[str, Any]) -> None:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in data.items() if v}
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(clean, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def forget() -> bool:
    try:
        path().unlink()
        return True
    except FileNotFoundError:
        return False


# --- Slack ---------------------------------------------------------------------------------------

def add_slack(name: str, url: str) -> str:
    name, url = slack_name(name), url.strip()
    if not valid_slack_name(name):
        raise KeysError("Name it with letters, digits, - or _ (at most 40), e.g. team or launch-updates.")
    if not valid_slack_webhook(url):
        raise KeysError("That isn't a Slack webhook URL (https://hooks.slack.com/services/…). In Slack: "
                        "api.slack.com/apps > your app > Incoming Webhooks > Add New Webhook.")
    data = load()
    slack = data.setdefault("slack", {})
    hooks = slack.setdefault("webhooks", {})
    if name not in hooks and len(hooks) >= MAX_WEBHOOKS:
        raise KeysError(f"At most {MAX_WEBHOOKS} Slack webhooks.")
    hooks[name] = url
    _save(data)
    return name


def remove_slack(name: str) -> bool:
    data = load()
    hooks = (data.get("slack") or {}).get("webhooks") or {}
    if hooks.pop(slack_name(name), None) is None:
        return False
    if not hooks:
        data.pop("slack", None)
    _save(data)
    return True


def set_signoff(text: str) -> None:
    data = load()
    if "slack" not in data:
        raise KeysError("Add a Slack webhook first: rigsby slack add NAME URL")
    data["slack"]["signoff"] = text.strip()[:200]
    _save(data)


# --- GitHub --------------------------------------------------------------------------------------

def set_github(token: str | None = None, default_repo: str | None = None) -> None:
    data = load()
    github = data.setdefault("github", {})
    if token is not None:
        if not valid_token(token):
            raise KeysError("That doesn't look like a GitHub token (one word, no spaces).")
        github["token"] = token.strip()
    if default_repo is not None:
        repo = default_repo.strip()
        if repo and not _REPO.match(repo):
            raise KeysError("The default repository must look like owner/name.")
        github["default_repo"] = repo
    if not github.get("token"):
        raise KeysError("Set a token first: rigsby github token")
    _save(data)


# --- Atlas ---------------------------------------------------------------------------------------

def check_atlas_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not valid_atlas_url(url):
        raise KeysError("Atlas's URL must be https on its public name, e.g. https://atlas.example.com "
                        "(the server won't call localhost or a bare IP address).")
    return url


def set_atlas(url: str, token: str) -> None:
    url = check_atlas_url(url)
    if not valid_token(token):
        raise KeysError("That doesn't look like an Atlas API token (`atlas token`).")
    data = load()
    data["atlas"] = {"url": url, "token": token.strip()}
    _save(data)


def remove(kind: str) -> bool:
    data = load()
    if data.pop(kind, None) is None:
        return False
    _save(data)
    return True


# --- for the server and for people ---------------------------------------------------------------

def for_server() -> dict[str, Any]:
    """`connectors.get`: what is set here, for one run."""
    return load()


def describe() -> list[str]:
    """One line per connector, without any secret."""
    data = load()
    slack, github, atlas = data.get("slack") or {}, data.get("github") or {}, data.get("atlas") or {}
    hooks = sorted((slack.get("webhooks") or {}))
    lines = [
        "Slack:  " + (f"posts to {', '.join(hooks)}" + (f" (sign-off: {slack['signoff']})" if slack.get("signoff") else "")
                      if hooks else "not set up (rigsby slack add NAME WEBHOOK_URL)"),
        "GitHub: " + (("token set" + (f", default repository {github['default_repo']}" if github.get("default_repo") else ""))
                      if github.get("token") else "not set up (rigsby github token)"),
        "Atlas:  " + (f"{atlas['url']}" if atlas.get("url") else "not set up (rigsby atlas setup URL)"),
    ]
    return lines
