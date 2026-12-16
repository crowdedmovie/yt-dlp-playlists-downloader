"""Store scheduled imports and submit due occurrences to the existing job runner."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from threading import Event, Thread
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tomlkit
from filelock import FileLock, Timeout

from .jobs import ActiveRunError, Job, TaskRun
from .settings import Mode, Playlist, PlaylistDocument, atomic_write, read_settings

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Schedule:
    name: str
    at: time
    timezone: str
    enabled: bool = True
    weekday: str | None = None
    confirm_replace: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip() or any(ord(char) < 32 for char in self.name):
            raise ValueError("Enter a task name on one line.")
        if not isinstance(self.at, time) or self.at.tzinfo is not None:
            raise ValueError("Enter an unqualified local time for the schedule.")
        if type(self.enabled) is not bool or type(self.confirm_replace) is not bool:
            raise ValueError("Schedule flags must be true or false.")
        if self.weekday is not None and self.weekday not in WEEKDAYS:
            raise ValueError("Choose a valid weekday.")
        try:
            ZoneInfo(self.timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Enter an IANA time zone such as Europe/Paris or UTC.") from exc

    def _on(self, day: date, zone: ZoneInfo) -> datetime:
        # A repeated wall time uses its first occurrence. A skipped wall time shifts across the gap.
        return datetime.combine(day, self.at, zone).astimezone(UTC)

    def _latest_day(self, now: datetime, zone: ZoneInfo) -> date:
        today = now.astimezone(zone).date()
        offset = (today.weekday() - WEEKDAYS.index(self.weekday)) % 7 if self.weekday else 0
        day = today - timedelta(days=offset)
        return day if self._on(day, zone) <= now else day - self.interval

    def latest(self, now: datetime) -> datetime:
        zone = ZoneInfo(self.timezone)
        return self._on(self._latest_day(now, zone), zone)

    def next(self, now: datetime) -> datetime:
        zone = ZoneInfo(self.timezone)
        return self._on(self._latest_day(now, zone) + self.interval, zone)

    @property
    def interval(self) -> timedelta:
        return timedelta(days=7 if self.weekday else 1)


@dataclass(frozen=True)
class ScheduledTask:
    id: str
    schedule: Schedule
    effective_from: datetime
    playlists: list[Playlist]
    revision: str


class TaskStore:
    def __init__(self, home: Path):
        self.home = home
        self.directory = home / "tasks"
        self.lock = FileLock(str(self.directory / "tasks.lock"), timeout=5)

    def document(self, task_id: str) -> PlaylistDocument:
        if not re.fullmatch(r"[a-f0-9]{32}", task_id):
            raise ValueError("Invalid task ID.")
        return PlaylistDocument(self.directory / f"{task_id}.toml")

    def read(self, task_id: str) -> ScheduledTask:
        document = self.document(task_id)
        revision = document.text()
        values = tomlkit.parse(revision).unwrap().get("schedule")
        if not isinstance(values, dict):
            raise ValueError("The task needs a [schedule] table.")
        effective = values.get("effective_from")
        if not isinstance(effective, datetime) or effective.utcoffset() is None:
            raise ValueError("The schedule needs an effective_from timestamp with a time zone.")
        schedule = Schedule(
            name=values.get("name"), at=values.get("at"), timezone=values.get("timezone"),
            enabled=values.get("enabled", True), weekday=values.get("weekday"),
            confirm_replace=values.get("confirm_replace", False),
        )
        return ScheduledTask(task_id, schedule, effective, document.parse(revision), revision)

    def catalogue(self) -> tuple[list[ScheduledTask], dict[str, str]]:
        tasks = []
        errors = {}
        for path in sorted(self.directory.glob("*.toml")):
            try:
                tasks.append(self.read(path.stem))
            except (OSError, ValueError) as exc:
                errors[path.name] = str(exc)
        return tasks, errors

    def save(
        self, task_id: str, schedule: Schedule, playlists: list[Playlist], indices: list[int | None],
        *, expected: str = "", now: datetime | None = None,
    ) -> None:
        self._validate_playlists(schedule, playlists)
        now = now or datetime.now(UTC)
        with self.lock:
            document = self.document(task_id)
            if document.text() != expected:
                raise ValueError("The task changed on disk. Reload it before saving.")
            if expected:
                previous = self.read(task_id)
                old = previous.schedule
                if (old.enabled, old.at, old.weekday, old.timezone) == (
                    schedule.enabled, schedule.at, schedule.weekday, schedule.timezone,
                ):
                    now = previous.effective_from
            metadata = {
                "name": schedule.name, "enabled": schedule.enabled, "at": schedule.at,
                "timezone": schedule.timezone, "effective_from": now, "confirm_replace": schedule.confirm_replace,
            }
            if schedule.weekday:
                metadata["weekday"] = schedule.weekday
            document.save(expected, playlists, indices, schedule=metadata)

    def set_enabled(self, task: ScheduledTask, enabled: bool) -> None:
        self.save(task.id, replace(task.schedule, enabled=enabled), task.playlists,
                  list(range(len(task.playlists))), expected=task.revision)

    def state(self, task_id: str) -> dict:
        path = self.document(task_id).path.with_suffix(".json")
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(values, dict):
            raise ValueError("Invalid scheduling state.")
        return values

    def _write_state(self, task_id: str, state: dict) -> None:
        atomic_write(self.document(task_id).path.with_suffix(".json"), json.dumps(state))

    @staticmethod
    def _validate_playlists(schedule: Schedule, playlists: list[Playlist]) -> None:
        if not playlists:
            raise ValueError("Add at least one playlist to the task.")
        if not schedule.confirm_replace and any(item.mode == Mode.REPLACE for item in playlists):
            raise ValueError("Confirm that this task can replace its destination albums on each run.")

    def _launch(self, task: ScheduledTask, due: datetime | None = None) -> Job:
        self._validate_playlists(task.schedule, task.playlists)
        return Job.launch(
            self.home, list(enumerate(task.playlists, 1)), read_settings(self.home), require_idle=True,
            task=TaskRun(task.id, task.schedule.name, due.isoformat() if due else None, task.schedule.timezone),
        )

    def run_now(self, task_id: str) -> Job:
        with self.lock:
            return self._launch(self.read(task_id))

    def dispatch_due(self, now: datetime) -> None:
        with self.lock:
            tasks, _ = self.catalogue()
            for task in tasks:
                try:
                    self._dispatch(task, now)
                except (OSError, ValueError, Timeout):
                    LOGGER.exception("Could not process schedule %s", task.id)

    def _dispatch(self, task: ScheduledTask, now: datetime) -> None:
        if not task.schedule.enabled:
            return
        due = task.schedule.latest(now)
        previous = self.state(task.id)
        last_due = previous.get("last_due")
        if due < task.effective_from or (last_due and due <= datetime.fromisoformat(last_due)):
            return
        if Job.active(self.home, task_id=task.id):
            return
        # Reserve the occurrence before starting a process so a restart never repeats it.
        state = {"last_due": due.isoformat(), "error": "The scheduler stopped before confirming submission."}
        self._write_state(task.id, state)
        try:
            job = self._launch(task, due)
        except ActiveRunError:
            self._write_state(task.id, previous)
        except (OSError, ValueError, Timeout) as exc:
            self._write_state(task.id, {**state, "error": str(exc)})
        else:
            self._write_state(task.id, {"last_due": due.isoformat(), "job_id": job.path.name})


def start_scheduler(home: Path) -> Event:
    """Start the timer with the app server, independently of browser sessions."""
    stopped = Event()
    store = TaskStore(home)

    def loop() -> None:
        while not stopped.is_set():
            try:
                store.dispatch_due(datetime.now(UTC))
            except (OSError, Timeout):
                LOGGER.exception("Could not check scheduled playlist imports")
            stopped.wait(5)

    Thread(target=loop, name="playlist-scheduler", daemon=True).start()
    return stopped
