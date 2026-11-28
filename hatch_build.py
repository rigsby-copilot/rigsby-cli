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
        url = server_url(root)
        (root / "rigsby_client" / "_build.py").write_text(
            f'"""Written by client/hatch_build.py when the package was built."""\n\nSERVER_URL = {url!r}\n')
