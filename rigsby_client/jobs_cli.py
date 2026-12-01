"""`rigsby job` and `rigsby jobs`: hand Claude Code work to a laptop and follow it (jobs.py, server jobs.py)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from rigsby_core.models.job import FINISHED, QUEUED, RUNNING, parse_repeat, parse_when, summary  # noqa: F401 (re-exported)

WAIT_POLL = 3.0


def folder_arg(folder: str | None) -> str:
    """A relative folder means this laptop's: make it absolute. '~' stays, for the laptop that runs it."""
    if not folder:
        return ""
    if folder.startswith(("~", "/")):
        return folder
    return str(Path(folder).resolve())


def when(ts: float) -> str:
    if not ts:
        return ""
    at = datetime.fromtimestamp(ts)
    today = datetime.now().date()
    if at.date() == today:
        return at.strftime("%H:%M")
    if at.date() == today + timedelta(days=1):
        return at.strftime("tomorrow %H:%M")
    return at.strftime("%b %d %H:%M")


def ago(ts: float) -> str:
    seconds = max(0, time.time() - ts)
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 5400:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def status_text(job: dict[str, Any]) -> str:
    status = str(job.get("status"))
    if status == QUEUED:
        return f"at {when(job['run_at'])}" if (job.get("run_at") or 0) > time.time() else "queued"
    if status == RUNNING:
        return f"running {ago(job.get('started_at') or time.time())}"
    return f"{status} {ago(job.get('finished_at') or time.time())} ago"


def ran_on(job: dict[str, Any]) -> str:
    """The laptop that runs it, marked when it's offline (its status is then the last one known)."""
    name = str(job.get("laptop_name") or "")
    return name + (" (offline)" if job.get("laptop_online") is False else "")


def job_line(job: dict[str, Any]) -> str:
    by = f"from {job.get('created_by')}" if job.get("created_by") else ""
    return f"{job['id']}  {status_text(job):<18} {ran_on(job):<14} {by:<16} {repeats(job)}{summary(job, 48)}"


def repeats(job: dict[str, Any]) -> str:
    return f"[{job['repeat']}] " if job.get("repeat") and job.get("status") not in FINISHED else ""


def print_list(listing: dict[str, Any]) -> None:
    laptops = listing.get("laptops") or []
    for lap in laptops:
        mark = "takes jobs" if lap.get("available") else f"no jobs: {lap.get('reason')}"
        print(f"  {lap['name']}: {mark}")
    if not laptops:
        print("  No laptop is online. Jobs on laptops that are offline show when they are back.")
    jobs = listing.get("jobs") or []
    print()
    if not jobs:
        print("No jobs.")
    for job in jobs:
        print(job_line(job))


def print_job(job: dict[str, Any]) -> None:
    print(f"Job {job['id']} on {ran_on(job) or 'a laptop'}: {status_text(job)}")
    print(f"  From:    {job.get('created_by') or '?'}")
    print(f"  Folder:  {job.get('folder')}")
    if job.get("run_at"):
        print(f"  Runs at: {when(job['run_at'])}")
    if job.get("repeat"):
        print(f"  Repeats: {job['repeat']}")
    if job.get("past_hours"):
        print(f"  Given:   the jobs of the {job['past_hours']:g} hours before it starts")
    print(f"  Prompt:  {job.get('prompt')}")
    if job.get("progress") and job.get("status") == RUNNING:
        print(f"  Now:     {job['progress']}")
    if job.get("origin") == "direct" and job.get("prompts"):
        print(f"  Prompts: {job['prompts']} (the conversation is in Claude Code on that laptop)")
    if job.get("turns") or job.get("cost_usd"):
        print(f"  Turns:   {job.get('turns', 0)}   cost: ${job.get('cost_usd', 0):.2f}")
    if job.get("error"):
        print(f"  Error:   {job['error']}")
    if job.get("result"):
        print("\n" + str(job["result"]))


def find(link, job_id: str) -> dict[str, Any] | None:
    listing = link.request("jobs.list", {}, timeout=60)
    jobs = [j for j in listing.get("jobs") or [] if str(j.get("id", "")).startswith(job_id)]
    return jobs[0] if len(jobs) == 1 else None


def follow(link, job_id: str) -> dict[str, Any] | None:
    """Prints progress until the job ends; the finished job (None if it went away)."""
    last = None
    while True:
        job = find(link, job_id)
        if job is None:
            return None
        line = job.get("progress") if job.get("status") == RUNNING else status_text(job)
        if line and line != last:
            print(f"  · {line}", flush=True)
            last = line
        if job.get("status") in FINISHED:
            return job
        time.sleep(WAIT_POLL)
