"""This profile's Slack, GitHub and Atlas keys, kept on this laptop and nowhere else.

The server holds no one's keys. When a run starts, it asks the profile's laptops for them
(`connectors.get`), uses them for that run only, and keeps them in memory. Any laptop of the profile
that has a key set can lend it, so set each one on at least one laptop that is usually online.

Stored in config_dir()/connectors.json (0600); `rigsby slack|github|atlas` change it (Slack's app token stays here: only
slack_agent.py uses it), and
`rigsby signout`, or signing in as someone else, deletes it with the laptop's key. The shapes are in rigsby_core/connectors.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from rigsby_core import config
from rigsby_core.connectors import valid_atlas_url, valid_slack_token, valid_token
from rigsby_core.models.action import _REPO

KINDS = ("slack", "github", "atlas")
OWNER = "owner"   # in connectors.json: the email whose keys these are


class KeysError(ValueError):
    """A key that can't be saved: the message says why."""


def path() -> Path:
    return config.config_dir() / "connectors.json"


def _read() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ours(data: dict[str, Any]) -> bool:
    """Whether these keys belong to the profile signed in now. A file from before keys named their owner
    counts if it was written since this sign-in, or if no other profile has used this laptop."""
    from rigsby_client import profile_store
    from rigsby_client.server_link import load_settings

    email = profile_store.active_email()
    if OWNER in data:
        return data[OWNER] == email
    settings = load_settings()
    try:
        if settings is not None and path().stat().st_mtime >= settings.paired_at:
            return True
    except OSError:
        return False
    others = [p for p in profile_store.profiles_dir().glob("*/owner.json")
              if p.parent.name != profile_store.slug(email)]
    return not others


def claim() -> None:
    """Marks keys that are ours with their owner (before signing in again, as the same profile)."""
    data = load()
    if data:
        _save(data)


def load() -> dict[str, Any]:
    """The signed-in profile's keys; another profile's are never used."""
    data = _read()
    if not _ours(data):
        return {}
    return {k: v for k, v in data.items() if k in KINDS and isinstance(v, dict)}


def _save(data: dict[str, Any]) -> None:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    from rigsby_client import profile_store

    clean = {k: v for k, v in data.items() if v}
    clean[OWNER] = profile_store.active_email()
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(clean, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def _require_signed_in() -> None:
    """Keys belong to a profile, so this laptop must be signed in to the Rigsby server first."""
    from rigsby_client.server_link import load_settings

    if load_settings() is None:
        raise KeysError("Sign in to your Rigsby server first: rigsby setup")


def forget() -> bool:
    try:
        path().unlink()
        return True
    except FileNotFoundError:
        return False


# --- Slack ---------------------------------------------------------------------------------------

SLACK_TOKENS = {"user_token": "xoxp-", "bot_token": "xoxb-", "app_token": "xapp-"}


def set_slack(**tokens: str | None) -> None:
    """Set any of user_token, bot_token, app_token (None or "" leaves one as it is)."""
    _require_signed_in()
    data = load()
    slack = dict(data.get("slack") or {})
    for name, value in tokens.items():
        if not value:
            continue
        prefix = SLACK_TOKENS[name]
        if not valid_slack_token(value, prefix):
            raise KeysError(f"That isn't a Slack {name.replace('_', ' ')} (it starts with {prefix}).")
        slack[name] = value.strip()
    if not (slack.get("user_token") or slack.get("bot_token")):
        raise KeysError("Rigsby needs the user token (xoxp-) or the bot token (xoxb-) to send messages.")
    data["slack"] = {k: v for k, v in slack.items() if k in (*SLACK_TOKENS, "signoff")}
    _save(data)


def set_signoff(text: str) -> None:
    data = load()
    if "slack" not in data:
        raise KeysError("Set Slack up first: rigsby slack setup")
    data["slack"]["signoff"] = text.strip()[:200]
    _save(data)


def bot_name(user_name: str) -> str:
    """What your bots are called in Slack (and other messaging apps): "<name> (rigsby)"."""
    return f"{user_name.strip()} (rigsby)"


def bot_description(user_name: str) -> str:
    return f"{user_name.strip()}'s Rigsby, co-pilot"


def slack_manifest(user_name: str) -> dict[str, Any]:
    """Paste into api.slack.com/apps > Create New App > From a manifest (`rigsby slack manifest`)."""
    name, description = bot_name(user_name)[:35], bot_description(user_name)[:140]
    return {
        "display_information": {"name": name, "description": description},
        "features": {
            "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True,
                         "messages_tab_read_only_enabled": False},
            "bot_user": {"display_name": name, "always_online": True},
            "assistant_view": {"assistant_description": description},
        },
        "oauth_config": {"scopes": {
            "user": ["chat:write", "im:write", "users:read", "channels:read", "groups:read"],
            "bot": ["assistant:write", "chat:write", "im:history", "im:read", "im:write",
                    "users:read", "channels:read", "groups:read"],
        }},
        "settings": {
            "event_subscriptions": {"bot_events": ["assistant_thread_started", "message.im"]},
            "interactivity": {"is_enabled": False},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


def slack_app_token() -> str:
    """Socket Mode's token (slack_agent.py); it never leaves this laptop."""
    token = str((load().get("slack") or {}).get("app_token") or "")
    return token if valid_slack_token(token, "xapp-") else ""


# --- GitHub --------------------------------------------------------------------------------------

def set_github(token: str | None = None, default_repo: str | None = None) -> None:
    _require_signed_in()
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
    _require_signed_in()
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
    """`connectors.get`: what is set here, for one run. Not Slack's app token: only Socket Mode, on
    this laptop, needs it."""
    data = load()
    if "slack" in data:
        data["slack"] = {k: v for k, v in data["slack"].items() if k != "app_token"}
    return data


def describe() -> list[str]:
    """One line per connector, without any secret."""
    data = load()
    slack, github, atlas = data.get("slack") or {}, data.get("github") or {}, data.get("atlas") or {}
    have = [label for key, label in (("user_token", "user"), ("bot_token", "bot"), ("app_token", "app"))
            if slack.get(key)]
    slack_line = (f"{', '.join(have)} token{'s' if len(have) > 1 else ''} set"
                  + ("; sends as you" if slack.get("user_token") else "; sends as the Rigsby app")
                  + ("; talk to Rigsby in Slack" if slack.get("app_token") and slack.get("bot_token") else "")
                  + (f" (sign-off: {slack['signoff']})" if slack.get("signoff") else ""))
    lines = [
        "Slack:  " + (slack_line if have else "not set up (rigsby slack setup)"),
        "GitHub: " + (("token set" + (f", default repository {github['default_repo']}" if github.get("default_repo") else ""))
                      if github.get("token") else "not set up (rigsby github token)"),
        "Atlas:  " + (f"{atlas['url']}" if atlas.get("url") else "not set up (rigsby atlas setup URL)"),
    ]
    return lines
