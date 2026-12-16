"""Verify schedule persistence, dispatch, and run visibility."""

import os
import unittest
from datetime import UTC, datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from streamlit.testing.v1 import AppTest

from yt_dlp_playlists_downloader.jobs import Job, Reporter
from yt_dlp_playlists_downloader.schedules import Schedule, TaskStore
from yt_dlp_playlists_downloader.settings import Mode, Playlist, read_settings

URL = "https://soundcloud.com/artist/sets/example"
WEB_APP = Path(__file__).resolve().parents[1] / "src" / "yt_dlp_playlists_downloader" / "web.py"


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.store = TaskStore(self.home)
        self.task_id = uuid4().hex
        self.settings = read_settings(self.home)

    def test_daily_wall_clock_and_weekly_weekday(self):
        daily = Schedule("Daily", time(22), "Europe/Paris")
        self.assertEqual(daily.next(datetime(2026, 3, 28, 22, tzinfo=UTC)),
                         datetime(2026, 3, 29, 20, tzinfo=UTC))
        weekly = Schedule("Weekly", time(2, 30), "Europe/Paris", weekdays=("Sunday",))
        self.assertEqual(weekly.latest(datetime(2026, 10, 25, 2, tzinfo=UTC)),
                         datetime(2026, 10, 25, 0, 30, tzinfo=UTC))
        self.assertEqual(weekly.next(datetime(2026, 10, 25, 2, tzinfo=UTC)),
                         datetime(2026, 11, 1, 1, 30, tzinfo=UTC))
        midweek = Schedule("Midweek", time(22), "Europe/Paris", weekdays=("Tuesday", "Wednesday"))
        self.assertEqual(midweek.next(datetime(2026, 12, 15, 22, tzinfo=UTC)),
                         datetime(2026, 12, 16, 21, tzinfo=UTC))
        self.assertEqual(midweek.next(datetime(2026, 12, 16, 22, tzinfo=UTC)),
                         datetime(2026, 12, 22, 21, tzinfo=UTC))

    def test_latest_missed_occurrence_is_submitted_once_even_after_history_deletion(self):
        self.store.save(
            self.task_id, Schedule("SoundCloud nightly", time(22), "Europe/Paris"),
            [Playlist(URL, mode=Mode.ADD)], [None], now=datetime(2026, 12, 12, tzinfo=UTC),
        )
        now = datetime(2026, 12, 16, 23, tzinfo=UTC)
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            manual = Job.launch(self.home, [], self.settings, require_idle=True)
            self.store.dispatch_due(now)
            scheduled = Job.active(self.home, task_id=self.task_id)
            self.assertEqual(Job.active(self.home).path, manual.path)
            self.assertEqual(scheduled.status()["task"]["scheduled_for"], "2026-12-16T21:00:00+00:00")
            self.assertEqual(scheduled.request()["playlists"][0][1]["mode"], "add")
            Reporter(scheduled).finish("completed")
            self.assertTrue(scheduled.delete_history())
            TaskStore(self.home).dispatch_due(now)
        self.assertEqual([job.path for job in Job.recent(self.home)], [manual.path])

    def test_scheduled_replace_uses_the_playlist_mode(self):
        schedule = Schedule("Replace", time(22), "UTC")
        playlists = [Playlist(URL, mode=Mode.REPLACE)]
        self.store.save(self.task_id, schedule, playlists, [None])
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            job = self.store.run_now(self.task_id)
        self.assertEqual(job.request()["playlists"][0][1]["mode"], "replace")

    def test_legacy_weekday_is_preserved_when_resaved(self):
        schedule = Schedule("Weekly", time(22), "UTC")
        self.store.save(self.task_id, schedule, [Playlist(URL)], [None])
        document = self.store.document(self.task_id)
        document.path.write_text(document.text().replace("weekdays = []", 'weekday = "Friday"\nconfirm_replace = true'),
                                 encoding="utf-8")
        task = self.store.read(self.task_id)
        self.assertEqual(task.schedule.weekdays, ("Friday",))
        self.store.set_enabled(task, False)
        self.assertIn('weekdays = ["Friday"]', document.text())
        self.assertNotIn("confirm_replace", document.text())

    def test_activity_filters_manual_runs_and_saved_tasks(self):
        self.store.save(self.task_id, Schedule("SoundCloud nightly", time(22), "UTC"),
                        [Playlist(URL, mode=Mode.ADD)], [None])
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            manual = Job.launch(self.home, [], self.settings)
            scheduled = self.store.run_now(self.task_id)
        with patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": str(self.home)}):
            app = AppTest.from_file(str(WEB_APP)).run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            history = next(item for item in app.selectbox if item.label == "Run history")
            self.assertEqual(history.value, manual.path.name)
            origin = next(item for item in app.selectbox if item.label == "Run origin")
            origin.set_value(self.task_id).run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            history = next(item for item in app.selectbox if item.label == "Run history")
            self.assertEqual(history.value, scheduled.path.name)
            self.assertIn("SoundCloud nightly", history.options[0])

    def test_create_and_pause_task_from_the_web_form(self):
        with patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": str(self.home)}):
            app = AppTest.from_file(str(WEB_APP)).run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            self.assertFalse(app.multiselect)
            next(item for item in app.text_input if item.label == "Task name").set_value("Nightly albums")
            next(item for item in app.selectbox if item.label == "Cadence").set_value("Weekly").run(timeout=15)
            next(item for item in app.multiselect if item.label == "Weekdays").set_value(["Tuesday", "Wednesday"])
            editor = app.dataframe[1].proto.id.split("-", 2)[-1]
            app.session_state[editor] = {"added_rows": [{"url": URL}], "edited_rows": {}, "deleted_rows": []}
            self.assertTrue(any("Paris · UTC" in label for item in app.selectbox
                                if item.label == "Time zone" for label in item.options))
            next(item for item in app.button if item.label == "Save task").click().run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            tasks, errors = self.store.catalogue()
            self.assertFalse(errors)
            task, = tasks
            self.assertEqual(task.schedule.name, "Nightly albums")
            self.assertEqual(task.schedule.weekdays, ("Tuesday", "Wednesday"))
            self.assertEqual(task.playlists, [Playlist(URL, mode=Mode.ADD)])
            next(item for item in app.button if item.label == "Pause schedule").click().run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            self.assertFalse(self.store.read(task.id).schedule.enabled)


if __name__ == "__main__":
    unittest.main()
