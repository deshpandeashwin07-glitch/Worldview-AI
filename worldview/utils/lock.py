"""Single heavy-job lock, so collection, AI batch and reports never overlap.

Uses a lock file holding the owner's process id. A lock left behind by a
crashed process (its PID no longer runs) is cleared automatically.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import psutil

log = logging.getLogger(__name__)


class JobLocked(RuntimeError):
    pass


class HeavyJobLock:
    def __init__(self, lock_dir: Path, job_name: str):
        self.path = lock_dir / "heavy_job.lock"
        self.job_name = job_name
        lock_dir.mkdir(parents=True, exist_ok=True)

    def _holder(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def acquire(self) -> None:
        holder = self._holder()
        if holder and psutil.pid_exists(int(holder.get("pid", -1))):
            raise JobLocked(f"'{holder.get('job')}' is already running (pid {holder.get('pid')})")
        if holder:
            log.warning("Clearing stale lock left by '%s' (pid %s)", holder.get("job"), holder.get("pid"))
            self.path.unlink(missing_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:   # another process won the race
            raise JobLocked("another heavy job started at the same moment") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "job": self.job_name, "since": time.time()}, fh)

    def release(self) -> None:
        holder = self._holder()
        if holder and holder.get("pid") == os.getpid():
            self.path.unlink(missing_ok=True)

    def __enter__(self) -> "HeavyJobLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
