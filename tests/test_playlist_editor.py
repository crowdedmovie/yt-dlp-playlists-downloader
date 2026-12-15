"""Regression coverage for rows added directly in Streamlit's playlist table."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from yt_dlp_playlists_downloader.settings import Mode, Playlist, PlaylistDocument


class PlaylistEditorTests(unittest.TestCase):
    def test_saves_new_row_with_blank_optional_fields(self):
        script = Path(__file__).resolve().parents[1] / "src" / "yt_dlp_playlists_downloader" / "web.py"
        url = "https://soundcloud.com/artist/sets/example"
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {"PLAYLIST_DOWNLOADER_DATA_DIR": temporary}):
            app = AppTest.from_file(str(script)).run(timeout=15)
            app.session_state["playlist_editor_1"] = {
                "edited_rows": {}, "deleted_rows": [], "added_rows": [{"url": url}],
            }
            next(button for button in app.button if button.label == "Save changes").click().run(timeout=15)
            self.assertFalse(app.exception, [item.message for item in app.exception])
            document = PlaylistDocument(Path(temporary) / "playlists.toml")
            self.assertEqual(document.parse(document.text()), [Playlist(url, mode=Mode.CREATE)])


if __name__ == "__main__":
    unittest.main()
