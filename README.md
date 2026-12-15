# yt-dlp-playlists-downloader

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/)
[![GPLv3](https://img.shields.io/badge/license-GPLv3-blue)](LICENSE)

`yt-dlp-playlists-downloader` is a Python app that downloads playlist tracks with `yt-dlp`, organizes them into artist and album folders, and applies ID3 metadata from TOML files.

It works well for YouTube and SoundCloud playlists because media extraction is handled by `yt-dlp`.

The [backlog](BACKLOG.md) records the planned Streamlit migration and Jellyfin workflow.

## Preview

![App preview](assets/preview1.png)

## Who Is This For

People who want to download multiple playlists and tag them cleanly for use in music players or media servers.

## Features

- Downloads YouTube and SoundCloud playlist entries from a TOML file as MP3
- Provides both GUI and CLI modes
- Organizes output under `Output/<Artist>/<Album - Artist>/` by default
- Applies artist, album, year, genre, title, and track number metadata
- Embeds a custom cover image or preserves the original downloaded thumbnail
- Can normalize audio with FFmpeg
- Processes multiple playlists in parallel

## Requirements

- Python 3.11 or newer
- `yt-dlp`
- FFmpeg

`yt-dlp` and FFmpeg must both be available in your `PATH`.

Python package metadata and dependencies are defined in `pyproject.toml`.

## Installation

1. Clone the repository, or download latest release.
2. Install the app:

```bash
python -m pip install .
```

3. Install `yt-dlp` if it is not already available:

```bash
python -m pip install -U "yt-dlp[default]"
```

4. Make sure FFmpeg is installed and available in your `PATH`.

For local development, install in editable mode instead:

```bash
python -m pip install -e .
```

`requirements.txt` also installs the project in editable mode for development workflows.

The .ico file of the app icon is available in `gui/assets`, to be used for shortcut of the app. 

## Data Files

On first run, the app creates default runtime files in a per-user app data folder:

- `playlists.toml`: playlist entries and metadata
- `config.toml`: persistent runtime defaults
- `logs/`: timestamped run logs

The seeded `playlists.toml` starts empty so the app will not download anything until you add playlist entries.

Default app data locations:

- Windows: `%APPDATA%/yt-dlp-playlists-downloader/`
- Linux: `$XDG_DATA_HOME/yt-dlp-playlists-downloader/`, or `~/.local/share/yt-dlp-playlists-downloader/` when `XDG_DATA_HOME` is not set

CLI flags and GUI controls can override values from `config.toml` when needed.

## `playlists.toml` Format

Each playlist is defined as a `[[playlists]]` entry.

Example:

```toml
[[playlists]]
url = "https://www.youtube.com/playlist?list=YOUR_PLAYLIST_ID"
artist = "Artist Name"
album = "Album Name"
year = 2024
genre = "Genre"
cover_url = "https://example.com/cover.jpg"
```

Supported playlist fields:

- `url`: required
- `artist`: optional
- `album`: optional
- `year`: optional
- `genre`: optional
- `cover_url`: optional

Optional fields may be omitted entirely.

## `config.toml` Format

`config.toml` stores persistent defaults for runtime behavior.

Example:

```toml
[settings]
output_dir = "Output"
max_workers = 5
keep_original_metadata = true
enable_normalization = false

# Optional:
# cookies_file = "youtube_cookies.txt"
```

Supported settings:

- `output_dir`
- `max_workers`
- `keep_original_metadata`
- `enable_normalization`
- `cookies_file`

## Config Precedence

Settings are resolved in this order:

1. CLI flags or GUI controls
2. `config.toml`
3. Built-in defaults

## Cover Image Behavior

The `cover_url` field can contain:

- A remote image URL such as `http://...` or `https://...`
- A local file path to an image

If a custom cover is provided, the app converts it to JPEG, saves it in the album folder, copies it to `Output/Covers/` by default, and embeds it into each MP3.

If no custom cover is provided, the app asks `yt-dlp` to embed the source thumbnail when possible.

## Usage

Run with the default app-data files:

```bash
yt-dlp-playlists-downloader
```

Show the built-in CLI help:

```bash
yt-dlp-playlists-downloader --help
```

Run the GUI:

```bash
yt-dlp-playlists-downloader-gui
```

When running directly from a repository checkout, `python main.py` and `python -m gui.app` are also available as quick compatibility entry points.

## CLI Options

- `playlists_file`: Optional path to the playlists TOML file. If omitted, the app uses `playlists.toml` from the app data folder.
- `--config`: Optional path to a config TOML file. If omitted, the app uses `config.toml` from the app data folder.
- `--cookies`: Optional cookies file passed to `yt-dlp`
- `--output-dir`: Base folder for downloads and the shared `Covers/` directory. Default: `Output`
- `--max-workers`: Number of playlists processed in parallel. Default: `5`
- `--keep-original-metadata`: `true` or `false`. When playlist metadata fields are missing, keep existing tags if `true`, or clear them if `false`. Default: `true`
- `--enable-normalization`: `true` or `false`. Enables FFmpeg loudness normalization after download and tagging. Default: `false`
- `--log-file`: Optional path for the run log. If omitted, a timestamped log is created under the app data `logs/` folder.

## Output Structure

Downloaded files are stored like this:

```text
Output/
  Covers/
  Artist Name/
    Album Name - Artist Name/
      Song Title.mp3
      Artist Name-Album Name-cover.jpg
```

## License

This project is licensed under the GNU General Public License v3.0. See [LICENSE](LICENSE) for the full license text.
