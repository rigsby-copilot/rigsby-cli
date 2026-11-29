"""Run history, kept on this laptop (the server keeps none; server/rigsby_server/run_relay.py).

When a run ends the server hands it to every connected laptop of the profile: its task (steps,
summary) and the phone screenshots it took. A laptop that was offline catches up from another laptop
when it connects (`runs.sync`). The portal reads the history from here.

    profiles/<profile>/runs/<YYYYMMDD-HHMMSS>/task.json, step_NN.png

Channel handlers (asked by the server):

    runs.store {id, task}             runs.shot {id, name, data_b64}
    runs.index {limit} -> {ids}       runs.fetch {id} -> {task, shots}     runs.fetch_shot {id, name} -> {data_b64}
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Callable

from rigsby_core import crypto

RUN_ID = re.compile(r"^\d{8}-\d{6}$")
SHOT = re.compile(r"^step_\d{2,}\.png$")
MAX_RUNS = 300


def default_dir() -> Path:
    from rigsby_client import profile_store

    return profile_store.data_dir("runs")


class RunHistory:
    def __init__(self, directory: Callable[[], Path] = default_dir):
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory()

    def _run(self, run_id: str) -> Path | None:
        return self.directory / run_id if RUN_ID.match(run_id or "") else None

    # --- reading (the portal) ------------------------------------------------------------------

    def ids(self, limit: int = MAX_RUNS) -> list[str]:
        root = self.directory
        if not root.is_dir():
            return []
        found = [p.name for p in root.iterdir() if RUN_ID.match(p.name) and (p / "task.json").is_file()]
        return sorted(found, reverse=True)[:limit]

    def list_runs(self, limit: int = MAX_RUNS) -> list[dict[str, Any]]:
        runs = []
        for run_id in self.ids(limit):
            task = self._task(run_id)
            if task is None:
                continue
            runs.append({
                "id": run_id, "objective": task.get("objective"), "status": task.get("status"),
                "summary": task.get("summary"), "source": task.get("source", "cli"),
                "selected_text": task.get("selected_text"), "started_at": task.get("started_at"),
                "finished_at": task.get("finished_at"), "step_count": len(task.get("steps") or []),
            })
        return runs

    def read_run(self, run_id: str) -> dict[str, Any] | None:
        task = self._task(run_id)
        if task is None:
            return None
        task["id"] = run_id
        task["screenshots"] = self._shots(run_id)
        return task

    def screenshot(self, run_id: str, name: str) -> bytes | None:
        d = self._run(run_id)
        if d is None or not SHOT.match(name or ""):
            return None
        f = d / name
        return f.read_bytes() if f.is_file() else None

    def _task(self, run_id: str) -> dict[str, Any] | None:
        d = self._run(run_id)
        try:
            return json.loads((d / "task.json").read_text()) if d is not None else None
        except (OSError, ValueError):
            return None

    def _shots(self, run_id: str) -> list[str]:
        d = self._run(run_id)
        return sorted(p.name for p in d.glob("step_*.png") if SHOT.match(p.name)) if d is not None and d.is_dir() else []

    # --- writing (from the server's relay) -----------------------------------------------------

    def store(self, run_id: str, task: dict[str, Any]) -> None:
        d = self._run(run_id)
        if d is None or not isinstance(task, dict):
            raise ValueError("not a run")
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "task.json.tmp"
        tmp.write_text(json.dumps(task, indent=2))
        tmp.replace(d / "task.json")
        self._prune()

    def store_shot(self, run_id: str, name: str, data: bytes) -> None:
        d = self._run(run_id)
        if d is None or not SHOT.match(name or "") or not d.is_dir():
            raise ValueError("not a screenshot of a known run")
        (d / name).write_bytes(data)

    def _prune(self) -> None:
        root = self.directory
        old = sorted((p for p in root.iterdir() if RUN_ID.match(p.name)), key=lambda p: p.name, reverse=True)[MAX_RUNS:]
        for d in old:
            shutil.rmtree(d, ignore_errors=True)

    # --- channel handlers ----------------------------------------------------------------------

    def handlers(self) -> dict[str, Callable[[dict[str, Any]], Any]]:
        from rigsby_core.channel import RemoteError

        def guard(fn):
            def handler(p: dict[str, Any]) -> Any:
                try:
                    return fn(p)
                except ValueError as e:
                    raise RemoteError("invalid", str(e)) from e
            return handler

        return {
            "runs.store": guard(lambda p: self.store(str(p.get("id", "")), p.get("task")) or {}),
            "runs.shot": guard(lambda p: self.store_shot(str(p.get("id", "")), str(p.get("name", "")),
                                                         crypto.unb64(str(p.get("data_b64", "")))) or {}),
            "runs.index": lambda p: {"ids": self.ids(int(p.get("limit") or MAX_RUNS))},
            "runs.fetch": lambda p: ({"task": t, "shots": self._shots(str(p.get("id", "")))}
                                     if (t := self._task(str(p.get("id", "")))) is not None else None),
            "runs.fetch_shot": lambda p: ({"data_b64": crypto.b64(data)}
                                          if (data := self.screenshot(str(p.get("id", "")), str(p.get("name", ""))))
                                          is not None else None),
        }
