"""Regression checks for edits and publication failures that could discard user data."""

import threading
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from yt_dlp_playlists_downloader.jellyfin import Jellyfin
from yt_dlp_playlists_downloader.jobs import Job, Reporter
from yt_dlp_playlists_downloader.library import Library
from yt_dlp_playlists_downloader.media import DownloadError, Inventory, download
from yt_dlp_playlists_downloader.settings import Playlist, PlaylistDocument, Settings


class WorkflowSafetyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.settings = Settings(str(self.home / "music"))
        self.cancel = threading.Event()

    def test_external_toml_edit_prevents_stale_save(self):
        document = PlaylistDocument(self.home / "playlists.toml")
        document.initialize()
        initial = document.text()
        first = Playlist("https://soundcloud.com/artist/sets/first")
        document.save(initial, [first], [None])
        latest = document.text()
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            document.save(initial, [], [])
        self.assertEqual(document.text(), latest)

    def test_replace_restores_previous_album_when_final_rename_fails(self):
        library = Library(self.settings)
        target = library.root / "Album"
        target.mkdir()
        (target / "original.mp3").write_bytes(b"existing file")
        stage = library.stage / "album-test"
        candidate = stage / "ready"
        candidate.mkdir(parents=True)
        rename = Path.rename

        def fail_final_move(path, destination):
            if path == candidate:
                raise OSError("Simulated rename failure")
            return rename(path, destination)

        with patch.object(Path, "rename", fail_final_move):
            with self.assertRaisesRegex(OSError, "Simulated rename failure"):
                library.publish(target, candidate, True, self.cancel, print)
        self.assertEqual((target / "original.mp3").read_bytes(), b"existing file")
        self.assertFalse((stage / "transaction.json").exists())

    def test_incomplete_download_is_available_for_add_but_rejected_for_replace(self):
        playlist = Playlist("https://soundcloud.com/artist/sets/album")
        inventory = Inventory("Album", ("first", "unavailable"))
        (self.home / "000001.mp3").write_bytes(b"downloaded audio")
        (self.home / "000001.info.json").write_text(
            '{"id":"first","title":"First","ext":"mp3"}', encoding="utf-8"
        )
        with patch("yt_dlp_playlists_downloader.media.command", side_effect=DownloadError("Unavailable")):
            tracks, warning = download(
                playlist, self.settings, inventory, self.home, self.cancel, print, require_complete=False
            )
            self.assertEqual([track.source_id for track in tracks], ["soundcloud:first"])
            self.assertIn("1/2", warning)
            with self.assertRaisesRegex(DownloadError, "1/2"):
                download(playlist, self.settings, inventory, self.home, self.cancel, print)

    def test_jellyfin_key_stays_out_of_the_job_snapshot(self):
        settings = replace(self.settings, publish=True, jellyfin_api_key="test-key")
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            job = Job.launch(self.home, [], settings, "scan")
        self.assertNotIn("jellyfin_api_key", job.request()["settings"])

    def test_jellyfin_uses_current_authorization_header(self):
        jellyfin = Jellyfin("http://localhost:8096", "test-key")
        with patch("yt_dlp_playlists_downloader.jellyfin.requests.request") as request:
            request.return_value.status_code = 204
            jellyfin.scan()
        self.assertEqual(request.call_args.kwargs["headers"], {"Authorization": 'MediaBrowser Token="test-key"'})

    def test_deleting_history_keeps_active_jobs_and_music_files(self):
        album = self.home / "music"
        album.mkdir()
        track = album / "track.mp3"
        track.write_bytes(b"existing track")
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            finished = Job.launch(self.home, [], self.settings, "run")
            active = Job.launch(self.home, [], self.settings, "run")
        Reporter(finished).finish("completed")

        self.assertTrue(finished.delete_history())
        self.assertFalse(finished.path.exists())
        self.assertFalse(active.delete_history())
        self.assertTrue(active.path.exists())
        self.assertEqual(track.read_bytes(), b"existing track")

    def test_guarded_launch_rejects_an_existing_queued_run(self):
        with patch("yt_dlp_playlists_downloader.jobs.subprocess.Popen"):
            first = Job.launch(self.home, [], self.settings, require_idle=True)
            with self.assertRaisesRegex(ValueError, "still active"):
                Job.launch(self.home, [], self.settings, require_idle=True)
            Reporter(first).finish("completed")
            second = Job.launch(self.home, [], self.settings, require_idle=True)
        self.assertNotEqual(second.path, first.path)


if __name__ == "__main__":
    unittest.main()
