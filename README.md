# yt-dlp-playlists-downloader

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/)
[![GPLv3](https://img.shields.io/badge/license-GPLv3-blue)](LICENSE)

Download YouTube and SoundCloud playlists as tagged MP3 albums. Use the local Streamlit interface or the CLI, with optional publication to a Jellyfin music library.

The [backlog](BACKLOG.md) tracks remaining work.

## Run locally

Install Python 3.11 or newer and FFmpeg. Make sure `ffmpeg` is on your `PATH`. For YouTube, install a JavaScript runtime supported by [yt-dlp](https://github.com/yt-dlp/yt-dlp/wiki/EJS), such as Deno or Node.js.

```sh
python -m pip install -e .
python main.py
```

In the **Playlists** tab, paste playlist links or import a TOML file, set the album metadata, then select **Start**. Follow the run in **Activity**. Use Streamlit's appearance menu to switch between light and dark.

The interface shows the path to its shared `playlists.toml`. An external edit appears in the table within a few seconds. **Save changes** writes table edits to the file. **Start** also saves them before taking a snapshot for the run. [Example playlist file](playlists.toml)

## CLI

```sh
yt-dlp-playlists-downloader --file playlists.toml
yt-dlp-playlists-downloader --url "https://www.youtube.com/playlist?list=YOUR_PLAYLIST_ID" --album "Soundtrack"
yt-dlp-playlists-downloader --row 2 --mode add
yt-dlp-playlists-downloader --row 2 --mode replace --confirm-replace
yt-dlp-playlists-downloader --test-workflow
yt-dlp-playlists-downloader --scan-only
```

With no file or URL, the CLI reads the shared `playlists.toml`. A one-off URL leaves that document unchanged. Use `--verbose` to see raw yt-dlp logs in the terminal. The CLI reports per-playlist results and returns a nonzero exit status for failed, interrupted, or cancelled runs, or when conflicts need review.

The app's data directory defaults to `%APPDATA%/yt-dlp-playlists-downloader/v2` on Windows and `$XDG_DATA_HOME/yt-dlp-playlists-downloader/v2` on Linux, using `~/.local/share` when `XDG_DATA_HOME` is unset. Set `PLAYLIST_DOWNLOADER_DATA_DIR` to override it.

## Albums and Jellyfin

By default, the app writes finished files to the local output directory shown in **Settings**. Each album has its own folder, with a shared album tag and track-level titles, artists and numbers. An album artist is optional. When the album name is blank, the app uses the source playlist title.

| Mode | Behavior |
| --- | --- |
| `create` | Skip the playlist if the album already exists. |
| `add` | Append new tracks and keep the original tracks and numbering. Possible duplicates with uncertain identity are reported for review. |
| `replace` | After confirmation and verification of the full new album, swap it into the destination. |

Create and add can publish available tracks when the source has unavailable entries. The batch reports partial results so you can retry in add mode. Replace requires every listed track.

To publish to Jellyfin, set `JELLYFIN_API_KEY` in the environment before launching the app. In **Settings**, enter the Jellyfin server URL and the writable music directory visible to this machine. Enable **Publish to Jellyfin** and save. This applies to subsequent batches. The app requests a scan after a batch publishes files. Use **Request Jellyfin scan** in **Diagnostics** or `--scan-only` to retry the scan separately.

The app stages album changes outside the destination, on the same filesystem. If the Jellyfin music directory's parent is unsuitable, configure a writable Jellyfin staging directory on that filesystem, outside the music directory.

## Workflow diagnostic

In **Diagnostics**, select **Test workflow**, or use `--test-workflow` in the CLI. It uses short generated tracks to check album creation, duplicate detection, append, replacement, and tag verification. Select a saved playlist in the interface or run `--test-workflow playlist --row 1` to exercise a real download of up to two entries. If publishing is enabled, the diagnostic requests a scan, checks Jellyfin's index, and removes its temporary album, with a final scan to verify cleanup.

## License

Licensed under GNU General Public License v3.0. See [LICENSE](LICENSE).
