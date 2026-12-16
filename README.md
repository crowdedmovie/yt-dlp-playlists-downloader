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

In the **Playlists** tab, paste playlist links or import a TOML file, then set the album metadata. Set **Row to download** to `0` for the whole table or enter a row number starting at `1`. Select **Start** and follow the run in **Activity**. While a manual run is queued or running, **Start** is disabled. Use **Stop** to request cancellation and wait for the run to stop before starting again. Use Streamlit's appearance menu to switch between light and dark.

The interface shows the path to its shared `playlists.toml`. An external edit appears in the table within a few seconds. **Save changes** writes table edits to the file. **Start** also saves them before taking a snapshot for the run. [Example playlist file](playlists.toml)

Set `PLAYLIST_DOWNLOADER_PORT` to choose a different port for the local web interface.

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

To publish to Jellyfin, enter the server URL, API key and absolute music directory path in **Settings**. The saved API key takes precedence over `JELLYFIN_API_KEY`. **Test Jellyfin connection** checks access to the music libraries and their albums. **Test music directory access** checks that the app can list the folder and write and remove a temporary file. The tests use the current form values.

Use a music directory path visible to the process running the app. If the music is stored in WSL, run the app in WSL and enter its Linux path. In testing, Windows could write to the WSL share, but the publication lock failed across that share.

Enable **Publish to Jellyfin** and save to publish subsequent batches and request a scan after copying. Use **Request Jellyfin scan** in **Diagnostics** or `--scan-only` to retry the scan separately.

The Jellyfin staging directory holds temporary album files for publication. It must be on the same filesystem as the music directory and outside it. Leave it blank to use a sibling folder automatically.

Under **Normalization settings**, adjust the loudness, peak and range targets and the validation limits for the encoded MP3. **Restore normalization defaults** resets the displayed values. Select **Save settings** to apply them.

## Workflow diagnostic

**Test workflow** checks the tags, publication modes and cleanup of a temporary album. **Sample tracks** uses generated audio. **Playlist from saved TOML** downloads up to the first two entries of the selected playlist. The CLI equivalents are `--test-workflow` and `--test-workflow playlist --row 1`. The test uses the local output directory by default. With **Publish to Jellyfin** on, it also verifies indexing and removal after cleanup.

**Request Jellyfin scan** and `--scan-only` request a scan and report whether Jellyfin accepted it. This action works independently of the publication toggle.

## Scheduled tasks

In **Scheduled tasks**, give the task a name and add its playlists. Daily schedules run every day. For a weekly schedule, choose one or more weekdays. The task runs at the same local time on each selected day. The time zone picker shows the current UTC offsets.

Each task has its own TOML file under the app data directory in `tasks/`. New rows default to **Add missing tracks**. Selecting **Replace** on a scheduled playlist authorizes replacement on every run. See [Albums and Jellyfin](#albums-and-jellyfin) for the behavior of each mode.

Use **Pause schedule** to suspend future runs. **Run now** launches the saved task once without changing its schedule. Each run uses the download and publication settings in effect at launch.

Keep the app running to trigger schedules, even with the browser closed. On restart, an enabled task catches up on its latest missed occurrence. Resuming a paused schedule starts with the next occurrence. A run targeting an occupied music directory stays queued until the destination lock is available.

If the app stops during job submission, check **Activity** for the run. The task reports unconfirmed submissions and offers **Run now** for a manual retry.

## Run history

Start, stop, saves, and connection tests show short notifications. Select a run in **Activity** to review its results, including the Jellyfin scan status and expandable logs.

**Activity** starts with manual runs. Use **Run origin** to see a scheduled task's progress and history.

**Delete this run** removes one finished run's history and logs. **Delete logs** removes all finished runs. Both keep the music files and leave queued or running jobs available.

## License

Licensed under GNU General Public License v3.0. See [LICENSE](LICENSE).
