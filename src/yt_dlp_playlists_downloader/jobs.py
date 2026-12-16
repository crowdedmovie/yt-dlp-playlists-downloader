"""Persistent batch snapshots, progress, and cancellation shared by the UI and CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from .media import Cancelled
from .settings import Playlist, Settings, atomic_write, read_settings
from .workflow import Result, run

ACTIVE = {"queued", "running"}


@dataclass(frozen=True)
class TaskRun:
    id: str
    name: str
    scheduled_for: str | None = None
    timezone: str | None = None


class ActiveRunError(ValueError):
    """A run already exists for the selected origin."""


class Job:
    def __init__(self, path: Path):
        self.path = path

    @classmethod
    def launch(
        cls, home: Path, playlists: list[tuple[int, Playlist]], settings: Settings, action: str = "run",
        *, require_idle: bool = False, task: TaskRun | None = None,
    ) -> Job:
        with FileLock(str(home / "jobs" / "launch.lock"), timeout=5):
            if require_idle and (active := cls.active(home, task_id=task.id if task else None)) is not None:
                raise ActiveRunError(f"Run {active.path.name[:7]} is still active. Wait for it to finish or stop it.")
            return cls._launch(home, playlists, settings, action, task)

    @classmethod
    def _launch(
        cls, home: Path, playlists: list[tuple[int, Playlist]], settings: Settings, action: str,
        task: TaskRun | None,
    ) -> Job:
        job = cls(home / "jobs" / uuid4().hex)
        job.path.mkdir(parents=True)
        settings_payload = asdict(settings)
        settings_payload.pop("jellyfin_api_key")
        for field in ("output_dir", "jellyfin_music_dir", "staging_dir", "cookies_file"):
            if settings_payload[field]:
                settings_payload[field] = str(Path(settings_payload[field]).expanduser().resolve())
        payload = {
            "action": action,
            "playlists": [[row, asdict(entry)] for row, entry in playlists],
            "settings": settings_payload,
        }
        atomic_write(job.path / "request.json", json.dumps(payload))
        atomic_write(job.path / "status.json", json.dumps({
            "status": "queued", "created": time.time(), "phase": "Queued", "results": [], "action": action,
            **({"task": asdict(task)} if task else {}),
        }))
        try:
            options = (
                {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                if os.name == "nt" else {"start_new_session": True}
            )
            with (job.path / "worker.log").open("a", encoding="utf-8") as stderr:
                subprocess.Popen(
                    [sys.executable, "-m", "yt_dlp_playlists_downloader.jobs", str(job.path)],
                    stdin=subprocess.DEVNULL, stdout=stderr, stderr=stderr, **options,
                )
        except OSError as exc:
            reporter = Reporter(job)
            reporter.finish("failed", str(exc))
            raise
        return job

    @classmethod
    def recent(cls, home: Path) -> list[Job]:
        recent = []
        for path in (home / "jobs").glob("*/status.json"):
            try:
                recent.append((path.parent.stat().st_ctime, path.parent))
            except FileNotFoundError:
                continue
        return [cls(path) for _, path in sorted(recent, reverse=True)]

    @classmethod
    def active(cls, home: Path, *, task_id: str | None = None) -> Job | None:
        queued = None
        for job in cls.recent(home):
            try:
                state = job.status()
            except FileNotFoundError:
                continue
            if (state.get("task") or {}).get("id") != task_id:
                continue
            if state["status"] == "running":
                return job
            if state["status"] == "queued" and queued is None:
                queued = job
        return queued

    def delete_history(self) -> bool:
        """Remove a finished run's logs, request, and result."""
        try:
            if self.status()["status"] in ACTIVE:
                return False
            shutil.rmtree(self.path)
        except FileNotFoundError:
            return False
        return True

    def status(self, check_worker: bool = True) -> dict:
        state = json.loads((self.path / "status.json").read_text(encoding="utf-8"))
        start_grace_elapsed = time.time() - state["created"] > 15
        if check_worker and state["status"] in ACTIVE and start_grace_elapsed:
            try:
                with FileLock(str(self.path / "worker.lock"), timeout=0):
                    state = self.status(check_worker=False)
                    if state["status"] in ACTIVE:
                        state.update(status="interrupted", phase="The worker exited before reporting a result.")
            except Timeout:
                pass
        return state

    def request_cancel(self) -> None:
        (self.path / "cancel").touch()

    def is_set(self) -> bool:
        return (self.path / "cancel").exists()

    def wait(self, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while not self.is_set() and time.monotonic() < deadline:
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
        return self.is_set()

    def request(self) -> dict:
        return json.loads((self.path / "request.json").read_text(encoding="utf-8"))

    def log_tail(self, filename: str, limit: int = 20_000) -> str:
        path = self.path / filename
        if not path.exists():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - limit))
            return stream.read().decode("utf-8", errors="replace")


class Reporter:
    def __init__(self, job: Job):
        self.job = job
        self.state = job.status(check_worker=False)

    def update(self, **changes) -> None:
        self.state.update(changes)
        atomic_write(self.job.path / "status.json", json.dumps(self.state, ensure_ascii=False))

    def log(self, message: str) -> None:
        with (self.job.path / "workflow.log").open("a", encoding="utf-8") as stream:
            stream.write(message + "\n")

    def raw(self, line: str) -> None:
        with (self.job.path / "yt-dlp.log").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def begin(self, row: int, album: str) -> None:
        self.update(row=row, album=album)

    def started(self) -> None:
        self.update(status="running")

    def progress(self, text: str) -> None:
        self.log(text)
        self.update(phase=text)

    def result(self, result: Result) -> None:
        self.log(f"Playlist {result.row} · {result.album}: {result.message}")
        self.update(results=[*self.state["results"], asdict(result)])

    def scan(self, status: str, message: str) -> None:
        self.log(message)
        self.update(scan={"status": status, "message": message})

    def finish(self, status: str, message: str = "") -> None:
        self.log(message or status)
        self.update(status=status, phase=message or status.capitalize())


def worker(path: Path) -> None:
    job = Job(path)
    with FileLock(str(path / "worker.lock"), timeout=0):
        reporter = Reporter(job)
        try:
            request = job.request()
            playlists = [(row, Playlist(**values)) for row, values in request["playlists"]]
            settings = Settings(**request["settings"])
            action = request["action"]
            if settings.publish or action == "scan":
                settings = replace(settings, jellyfin_api_key=read_settings(path.parent.parent).jellyfin_api_key)
            state = run(playlists, settings, job, reporter, action)
        except Cancelled as exc:
            reporter.finish("cancelled", str(exc))
        except Exception as exc:
            reporter.finish("failed", f"{reporter.state['phase']}: {exc}")
        else:
            reporter.finish(state)


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
