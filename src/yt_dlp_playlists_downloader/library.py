"""Resolve album destinations and publish complete, verified files."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unicodedata
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import mutagen
from mutagen.mp3 import MP3

from .media import SOURCE_TAG, Track, check_cancel
from .settings import Playlist, Settings, atomic_write

AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma", ".alac", ".m4b"}


def key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def name(text: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")
    cleaned = cleaned[:85].rstrip(" .") or "Unknown"
    if re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", cleaned.split(".")[0], re.I):
        return f"_{cleaned}"
    return cleaned


def resolve_path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def check_music_directory(value: str) -> Path:
    directory = Path(value.strip()).expanduser()
    if not directory.is_absolute():
        raise ValueError("Enter the absolute filesystem path to the Jellyfin music directory.")
    if not directory.is_dir():
        raise ValueError("The Jellyfin music directory does not exist or cannot be accessed.")
    with os.scandir(directory) as entries:
        next(entries, None)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".playlist-access-") as probe:
        probe.write(b"playlist directory access check")
        probe.flush()
    return directory.resolve()


@dataclass(frozen=True)
class StoredTrack:
    path: Path
    title: str
    artist: str
    album: str
    album_artist: str
    year: str
    number: int
    duration: float
    source_id: str


def read_track(path: Path) -> StoredTrack | None:
    try:
        audio = mutagen.File(path, easy=True)
        if audio is None or audio.info is None:
            return None

        def tag(label: str) -> str:
            return str((audio.get(label, []) or [""])[0])

        source_id = ""
        if path.suffix.casefold() == ".mp3":
            tags = MP3(path).tags
            frame = tags and tags.get(f"TXXX:{SOURCE_TAG}")
            if frame:
                source_id = str(frame.text[0])
        number = re.match(r"[0-9]+", tag("tracknumber"))
        return StoredTrack(
            path, tag("title") or path.stem, tag("artist"), tag("album"), tag("albumartist"),
            tag("date")[:4], int(number.group()) if number else 0, float(audio.info.length), source_id,
        )
    except (OSError, ValueError, mutagen.MutagenError):
        return None


@dataclass(frozen=True)
class Album:
    path: Path
    tracks: tuple[StoredTrack, ...]

    def label(self) -> str:
        artist = next((track.album_artist or track.artist for track in self.tracks
                       if track.album_artist or track.artist), "Unknown artist")
        year = next((track.year for track in self.tracks if track.year), "Unknown year")
        return f"{artist} · {year} · {self.path.name}"


class AmbiguousAlbum(ValueError):
    def __init__(self, album: str, candidates: dict[str, str]):
        super().__init__("Several albums match. Select the destination album and retry.")
        self.album = album
        self.candidates = candidates


def matching_albums(root: Path, cancel) -> list[Album]:
    result = []
    for folder, directories, files in os.walk(root, followlinks=False):
        check_cancel(cancel)
        path = Path(folder)
        directories[:] = [
            item for item in directories
            if not item.startswith(".") and (path / item).resolve() == path / item
        ]
        if path == root:
            continue
        tracks = []
        for filename in sorted(files):
            file = path / filename
            if file.suffix.casefold() not in AUDIO_EXTENSIONS:
                continue
            track = read_track(file) if file.resolve() == file else None
            if track is not None:
                tracks.append(track)
        if tracks:
            result.append(Album(path, tuple(tracks)))
    return result


class Library:
    def __init__(self, settings: Settings):
        if not settings.output_dir.strip():
            raise ValueError("Set a local output directory.")
        if settings.publish and not settings.jellyfin_music_dir.strip():
            raise ValueError("Set the Jellyfin music directory before enabling publication.")
        self.root = resolve_path(settings.jellyfin_music_dir if settings.publish else settings.output_dir)
        if self.root == self.root.parent:
            raise ValueError("Choose a dedicated music directory, below the filesystem root.")
        if settings.publish and not self.root.is_dir():
            raise ValueError("The configured Jellyfin music directory does not exist.")
        self.root.mkdir(parents=True, exist_ok=True)
        destination_stage = self.root.parent / f".{self.root.name}.playlist-downloader"
        stage_base = (
            resolve_path(settings.staging_dir) if settings.publish and settings.staging_dir else destination_stage
        )
        if stage_base == self.root or stage_base.is_relative_to(self.root):
            raise ValueError("Use a staging directory outside the music destination.")
        stage_key = sha256(os.path.normcase(str(self.root)).encode()).hexdigest()[:16]
        self.stage = stage_base / stage_key
        if self.stage.resolve() != self.stage:
            raise ValueError("The publication staging directory must be a regular directory.")
        self.stage.mkdir(parents=True, exist_ok=True)
        if self.stage.stat().st_dev != self.root.stat().st_dev:
            raise ValueError("The staging and destination directories must be on the same filesystem.")

    def recover(self, report) -> None:
        for pending in self.stage.glob("album-*/transaction.json"):
            directory = pending.parent
            previous = directory / "previous"
            target = self.root / json.loads(pending.read_text(encoding="utf-8"))["target"]
            if directory.resolve() != directory or target.parent.resolve() != target.parent:
                raise ValueError("A publication recovery path has changed. Check the staging directory.")
            if not target.is_relative_to(self.root) or target == self.root or target.resolve() != target:
                raise ValueError("An invalid publication recovery target was found.")
            if previous.exists() and not target.exists():
                previous.rename(target)
                report(f"Restored interrupted publication: {target.name}")
            if previous.exists():
                report(f"Previous album retained at {previous}")
            pending.unlink()
            candidate = directory / "ready"
            if candidate.exists():
                shutil.rmtree(candidate)
            if not any(directory.iterdir()):
                directory.rmdir()

    def find(self, playlist: Playlist, albums: list[Album]) -> Album | None:
        matches = [album for album in albums if any(key(track.album) == key(playlist.album) for track in album.tracks)]
        if playlist.target:
            return self._selected(playlist.target, matches)
        for value, attribute in ((playlist.album_artist, "album_artist"), (playlist.year, "year")):
            if value:
                exact = [album for album in matches if any(
                    key(getattr(track, attribute)) == key(value) for track in album.tracks
                )]
                unspecified = [album for album in matches if not any(
                    getattr(track, attribute) for track in album.tracks
                )]
                matches = exact or unspecified
        if len(matches) > 1:
            relative_labels = {album.path.relative_to(self.root).as_posix(): album.label() for album in matches}
            candidates = {
                path: f"{label} · {path}" if list(relative_labels.values()).count(label) > 1 else label
                for path, label in relative_labels.items()
            }
            raise AmbiguousAlbum(playlist.album, candidates)
        return next(iter(matches), None)

    def _selected(self, target: str, candidates: list[Album]) -> Album:
        for album in candidates:
            if album.path.relative_to(self.root).as_posix() == target:
                return album
        raise ValueError("The selected destination is no longer a matching album.")

    def new_path(self, playlist: Playlist) -> Path:
        artist_dir = self.root / name(playlist.album_artist or "Albums")
        path = artist_dir / name(playlist.album)
        if playlist.year and path.exists():
            path = artist_dir / name(f"{playlist.album} ({playlist.year})")
        if path.resolve() != path or path.exists():
            raise ValueError(f"The destination folder {path.name} already exists with different or unreadable tags.")
        return path

    def validate_existing(self, album: Album, playlist: Playlist) -> None:
        if album.path.resolve() != album.path or any(
            key(track.album) != key(playlist.album) for track in album.tracks
        ):
            raise ValueError("The destination contains different album tags.")
        tracks = {track.path for track in album.tracks}
        for entry in album.path.iterdir():
            if entry.resolve() != entry or entry.is_dir() or (
                entry.suffix.casefold() in AUDIO_EXTENSIONS and entry not in tracks
            ):
                raise ValueError("The destination contains a subdirectory, link, or unreadable audio file.")

    def publish(self, target: Path, candidate: Path, replacing: bool, cancel, report) -> None:
        check_cancel(cancel)
        if target.resolve() != target or not target.is_relative_to(self.root):
            raise ValueError("The destination path is outside the music directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() != replacing:
            raise ValueError("The destination changed during preparation. Retry the playlist.")
        if not replacing:
            candidate.rename(target)
            return
        previous = candidate.parent / "previous"
        marker = candidate.parent / "transaction.json"
        atomic_write(marker, json.dumps({"target": target.relative_to(self.root).as_posix()}))
        target.rename(previous)
        try:
            candidate.rename(target)
        except OSError:
            previous.rename(target)
            marker.unlink()
            raise
        try:
            shutil.rmtree(previous)
            marker.unlink()
        except OSError as exc:
            report(f"Published, but the previous album could not be fully removed from {previous}: {exc}")


def additions(tracks: list[Track], existing: tuple[StoredTrack, ...]) -> tuple[list[Track], int, list[str]]:
    source_ids = {track.source_id for track in existing if track.source_id}
    incoming = []
    skipped = 0
    conflicts = []
    for track in tracks:
        if track.source_id in source_ids:
            skipped += 1
            continue
        if any(
            key(old.title) == key(track.title)
            and (not old.artist or not track.artist or key(old.artist) == key(track.artist))
            and (not track.duration or abs(old.duration - track.duration) <= 2)
            for old in existing
        ):
            conflicts.append(track.title)
            continue
        incoming.append(track)
        source_ids.add(track.source_id)
    return incoming, skipped, conflicts
