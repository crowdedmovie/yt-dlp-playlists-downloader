"""Regression coverage for the playlist editor and Streamlit action feedback."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from yt_dlp_playlists_downloader.jobs import Job, Reporter
from yt_dlp_playlists_downloader.settings import Mode, Playlist, PlaylistDocument, read_settings

WEB_APP = Path(__file__).resolve().parents[1] / "src" / "yt_dlp_playlists_downloader" / "web.py"


class PlaylistEditorTests(unittest.TestCase):
    def test_saves_new_row_with_blank_optional_fields(self):
        url = "https://soundcloud.com/artist/sets/example"
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": temporary}):
            app = AppTest.from_file(str(WEB_APP)).run(timeout=15)
            app.session_state["playlist_editor_1"] = {
                "edited_rows": {}, "deleted_rows": [], "added_rows": [{"url": url}],
            }
            next(button for button in app.button if button.label == "Save changes").click().run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            document = PlaylistDocument(Path(temporary) / "playlists.toml")
            self.assertEqual(document.parse(document.text()), [Playlist(url, mode=Mode.CREATE)])

    def test_start_stays_disabled_until_the_run_has_stopped(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": temporary}):
            home = Path(temporary)
            document = PlaylistDocument(home / "playlists.toml")
            document.save("", [Playlist("https://soundcloud.com/artist/sets/example")], [None])
            app = AppTest.from_file(str(WEB_APP)).run(timeout=15)

            def button(label):
                return next(item for item in app.button if item.label == label)

            with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
                button("Start").click().run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            job, = Job.recent(home)
            self.assertTrue(button("Start").proto.disabled)
            self.assertFalse(button("Stop").proto.disabled)
            self.assertIn("launched", app.get("toast")[0].proto.body)

            button("Stop").click().run(timeout=15)
            self.assertTrue(job.is_set())
            self.assertTrue(button("Start").proto.disabled)
            self.assertTrue(button("Stop").proto.disabled)
            self.assertIn("Stop requested", app.get("toast")[0].proto.body)

            Reporter(job).finish("cancelled")
            app.run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            self.assertFalse(button("Start").proto.disabled)


class ActionFeedbackTests(unittest.TestCase):
    def test_jellyfin_connection_uses_a_toast_and_run_scan_keeps_its_notice(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": temporary}):
            home = Path(temporary)
            settings = read_settings(home)
            with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
                job = Job.launch(home, [], settings, "scan")
            reporter = Reporter(job)
            reporter.scan("requested", "Jellyfin accepted the scan request.")
            reporter.finish("completed")

            app = AppTest.from_file(str(WEB_APP)).run(timeout=15)
            connect = next(button for button in app.button if button.label == "Test Jellyfin connection")
            with patch("yt_dlp_playlists_downloader.jellyfin.Jellyfin", autospec=True) as jellyfin:
                status = jellyfin.return_value.music_libraries
                status.return_value = [("Music", 3, "Example album")]
                connect.click().run(timeout=15)
                self.assertEqual(len(app.get("toast")), 1)
                self.assertIn("Album count is 3", app.get("toast")[0].proto.body)
                self.assertTrue(any("Jellyfin accepted the scan request" in item.value for item in app.info))

                status.side_effect = RuntimeError("Connection failed.")
                next(button for button in app.button if button.label == "Test Jellyfin connection").click().run(timeout=15)
                self.assertIn("Connection failed.", app.get("toast")[0].proto.body)
                self.assertFalse(app.error)
            app.run(timeout=15)
            self.assertFalse(app.get("toast"))
            self.assertTrue(any("Jellyfin accepted the scan request" in item.value for item in app.info))


if __name__ == "__main__":
    unittest.main()
