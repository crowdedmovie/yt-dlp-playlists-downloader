"""Application settings and the shared playlist document."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit
from filelock import FileLock


class Mode(StrEnum):
    CREATE = "create"
    ADD = "add"
    REPLACE = "replace"


NORMALIZATION_LIMITS = {
    "target_lufs": (-70.0, -5.0),
    "target_peak": (-9.0, 0.0),
    "loudness_range": (1.0, 50.0),
    "max_encoded_peak": (-9.0, 0.0),
    "loudness_tolerance": (0.1, 10.0),
}


@dataclass(frozen=True)
class Playlist:
    url: str
    album: str = ""
    album_artist: str = ""
    artist: str = ""
    year: str = ""
    genre: str = ""
    cover: str = ""
    mode: str = Mode.CREATE
    target: str = ""

    @classmethod
    def parse(cls, values: dict) -> Playlist:
        clean = {}
        for field in fields(cls):
            value = values.get(field.name, "" if field.name != "mode" else Mode.CREATE)
            if field.name == "year" and type(value) is int:
                value = str(value)
            if not isinstance(value, str):
                raise ValueError(f"{field.name} must be text.")
            if any(ord(character) < 32 for character in value):
                raise ValueError(f"{field.name} must be on a single line.")
            clean[field.name] = value.strip()
        playlist = cls(**clean)
        playlist.source
        Mode(playlist.mode)
        if playlist.year and not re.fullmatch(r"[0-9]{4}", playlist.year):
            raise ValueError("Year must have four digits.")
        return playlist

    @property
    def source(self) -> str:
        parsed = urlsplit(self.url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"https", "http"} or parsed.username or parsed.password or any(
            character.isspace() for character in self.url
        ):
            raise ValueError("Enter a YouTube or SoundCloud playlist URL.")
        for domain, source in (("youtube.com", "youtube"), ("youtu.be", "youtube"),
                               ("soundcloud.com", "soundcloud")):
            if host == domain or host.endswith(f".{domain}"):
                return source
        raise ValueError("Enter a YouTube or SoundCloud playlist URL.")


@dataclass(frozen=True)
class Settings:
    output_dir: str
    publish: bool = False
    normalize: bool = False
    jellyfin_url: str = ""
    jellyfin_music_dir: str = ""
    staging_dir: str = ""
    cookies_file: str = ""
    jellyfin_api_key: str = field(default="", repr=False)
    target_lufs: float = -15.0
    target_peak: float = -2.0
    loudness_range: float = 11.0
    max_encoded_peak: float = -1.5
    loudness_tolerance: float = 1.5

    def __post_init__(self) -> None:
        for key, (minimum, maximum) in NORMALIZATION_LIMITS.items():
            value = getattr(self, key)
            if type(value) not in (int, float) or not minimum <= value <= maximum:
                raise ValueError(f"{key} must be between {minimum:g} and {maximum:g}.")
        if self.max_encoded_peak < self.target_peak:
            raise ValueError("The maximum encoded peak must be at least as high as the target true peak.")


def data_home() -> Path:
    if path := os.environ.get("PLAYLIST_DOWNLOADER_DATA_DIR"):
        return Path(path).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "yt-dlp-playlists-downloader" / "v2"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_settings(home: Path) -> Settings:
    path = home / "settings.toml"
    if not path.exists():
        return Settings(str(home / "Output"))
    raw = tomlkit.parse(path.read_text(encoding="utf-8")).unwrap()
    values = asdict(Settings(str(home / "Output")))
    for key, default in values.items():
        if key in raw:
            if key in NORMALIZATION_LIMITS:
                if type(raw[key]) not in (int, float):
                    raise ValueError(f"{key} must be numeric.")
                values[key] = float(raw[key])
            elif not isinstance(raw[key], type(default)):
                raise ValueError(f"{key} must be a {type(default).__name__}.")
            else:
                values[key] = raw[key]
    return Settings(**values)


def write_settings(home: Path, settings: Settings) -> None:
    path = home / "settings.toml"
    with FileLock(str(path) + ".lock", timeout=5):
        atomic_write(path, tomlkit.dumps(asdict(settings)))


class PlaylistDocument:
    """Parse and update playlist tables, preserving unchanged TOML and comments."""

    def __init__(self, path: Path):
        self.path = path

    def text(self) -> str:
        return self.path.read_text(encoding="utf-8-sig") if self.path.exists() else ""

    def initialize(self) -> None:
        if self.path.exists():
            return
        with FileLock(str(self.path) + ".lock", timeout=5):
            if not self.path.exists():
                atomic_write(self.path, "# Add [[playlists]] tables here, or use the Streamlit editor.\n")

    @staticmethod
    def parse(text: str) -> list[Playlist]:
        tables = tomlkit.parse(text).unwrap().get("playlists", [])
        if not isinstance(tables, list):
            raise ValueError("Expected [[playlists]] tables.")
        playlists = []
        for index, values in enumerate(tables, 1):
            try:
                if not isinstance(values, dict):
                    raise ValueError("Expected a playlist table.")
                playlists.append(Playlist.parse(values))
            except ValueError as exc:
                raise ValueError(f"Playlist {index}: {exc}") from exc
        return playlists

    def save(
        self, expected: str, playlists: list[Playlist], indices: list[int | None],
        *, schedule: dict | None = None,
    ) -> str:
        with FileLock(str(self.path) + ".lock", timeout=5):
            if self.text() != expected:
                raise ValueError("The playlist file changed on disk. Reload it or reapply your draft.")
            document = tomlkit.parse(expected)
            original = document.get("playlists", [])
            result = tomlkit.aot()
            for playlist, index in zip(playlists, indices, strict=True):
                table = original[index] if index is not None else tomlkit.table()
                for key, value in asdict(playlist).items():
                    if key in table and str(table[key]) == value:
                        continue
                    if value and (key != "mode" or value != Mode.CREATE or key in table):
                        table[key] = str(value)
                    elif key in table:
                        del table[key]
                result.append(table)
            document["playlists"] = result if result else []
            if schedule is not None:
                table = document.setdefault("schedule", tomlkit.table())
                for legacy_key in ("weekday", "confirm_replace"):
                    table.pop(legacy_key, None)
                for key, value in schedule.items():
                    if table.get(key) != value:
                        table[key] = value
            updated = tomlkit.dumps(document)
            if updated != expected:
                atomic_write(self.path, updated)
            return updated
