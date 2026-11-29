"""Build hook: fixes the Rigsby server's URL into the package (rigsby_client/_build.py).

The URL comes from RIGSBY_SERVER_URL in the environment, else from RIGSBY_SERVER_URL in the repository's
.env, else the default (https://server.rigsby.rahulbaradol.in). Only that one key is read from .env.
"""

from __future__ import annotations

import os
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

KEY = "RIGSBY_SERVER_URL"
DEFAULT = "https://server.rigsby.rahulbaradol.in"


def server_url(root: Path) -> str:
    if url := os.environ.get(KEY, "").strip():
        return url
    for env_file in (root / ".env", root.parent / ".env"):
        try:
            lines = env_file.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and name.strip() == KEY and value.strip().strip("'\""):
                return value.strip().strip("'\"")
    return DEFAULT


class ServerUrlHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        root = Path(self.root)
        built = root / "rigsby_client" / "_build.py"
        # Building the wheel from an sdist: keep the URL the sdist was made with (unless one is given).
        if not ((root / "PKG-INFO").exists() and built.exists() and not os.environ.get(KEY, "").strip()):
            url = server_url(root)
            built.write_text(f'"""Written by client/hatch_build.py when the package was built."""\n\nSERVER_URL = {url!r}\n')
        # A published package without the portal would have a blank Rooms/Memory page: refuse to build one.
        static = root / "rigsby_client" / "portal" / "static"
        if version != "editable" and not (static / "index.html").exists():
            raise RuntimeError("The portal isn't built: run `cd client/web && npm ci && npm run build` first.")
        # The portal bundles React (MIT): its notices must ship with it (written by `npm run build`).
        if version != "editable" and not (static / "THIRD_PARTY_NOTICES.txt").exists():
            raise RuntimeError("THIRD_PARTY_NOTICES.txt is missing: run `cd client/web && npm run build` again.")
