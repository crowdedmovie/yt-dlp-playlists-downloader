"""Extract playlist entries, encode audio, and write final MP3 metadata."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import requests
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK, TXXX
from mutagen.mp3 import MP3
from PIL import Image

from .settings import Playlist, Settings

SOURCE_TAG = "playlist-downloader-source"


class Cancelled(Exception):
    """A user stopped the current operation."""


class DownloadError(RuntimeError):
    """yt-dlp reported that at least one source item could not be downloaded."""


def check_cancel(cancel) -> None:
    if cancel.is_set():
        raise Cancelled("Cancelled.")


def command(args: list[str], cancel, log=None) -> str:
    check_cancel(cancel)
    if log is None:
        with subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace"
        ) as process:
            while True:
                try:
                    output, error = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if cancel.is_set():
                        process.kill()
                        process.communicate()
                        raise Cancelled("Cancelled.")
            check_cancel(cancel)
            if process.returncode:
                raise RuntimeError(error.strip()[-1800:] or f"{args[0]} exited with {process.returncode}.")
            return output + "\n" + error

    finished = threading.Event()
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    ) as process:
        def watch():
            while not finished.wait(0.25):
                if cancel.is_set() and process.poll() is None:
                    process.kill()
                    return

        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
        try:
            for line in process.stdout:
                log(line.rstrip())
            code = process.wait()
        finally:
            finished.set()
            monitor.join()
        check_cancel(cancel)
        if code:
            raise DownloadError(f"yt-dlp exited with status {code}. See the download log.")
    return ""


@dataclass(frozen=True)
class Inventory:
    album: str
    ids: tuple[str, ...]


@dataclass(frozen=True)
class Track:
    path: Path
    source_id: str
    title: str
    artist: str
    duration: float
    thumbnail: Path | None = None


def yt_command(settings: Settings) -> list[str]:
    args = [sys.executable, "-X", "utf8", "-m", "yt_dlp", "--ignore-config", "--no-color",
            "--socket-timeout", "15"]
    if shutil.which("node"):
        args.extend(("--js-runtimes", "node"))
    if settings.cookies_file:
        args.extend(("--cookies", str(Path(settings.cookies_file).expanduser().resolve())))
    return args


def inventory(playlist: Playlist, settings: Settings, cancel) -> Inventory:
    output = command(
        [*yt_command(settings), "--flat-playlist", "--dump-single-json", "--", playlist.url], cancel
    )
    try:
        data, _ = json.JSONDecoder().raw_decode(output.lstrip())
    except ValueError as exc:
        raise RuntimeError("yt-dlp did not return a playlist inventory.") from exc
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries or any(not item or not item.get("id") for item in entries):
        raise ValueError("The URL must provide a non-empty playlist with identifiable entries.")
    album = playlist.album or data.get("title")
    if not album:
        raise ValueError("Enter an album name for this playlist.")
    return Inventory(album, tuple(str(item["id"]) for item in entries))


def download(
    playlist: Playlist, settings: Settings, listing: Inventory, directory: Path, cancel, log,
    require_complete: bool = True, max_tracks: int | None = None,
) -> tuple[list[Track], str]:
    expected_ids = listing.ids[:max_tracks]
    selection = ["--playlist-items", f"1:{max_tracks}"] if max_tracks else []
    failure = None
    try:
        command(
            [
                *yt_command(settings), "--yes-playlist", "--no-abort-on-error", "--newline",
                "--no-mtime", "-f", "bestaudio/best", "--write-info-json", "--windows-filenames",
                "--no-write-playlist-metafiles", "--abort-on-unavailable-fragments",
                *selection,
                *(("--write-thumbnail",) if not playlist.cover else ()),
                "-o", str(directory / "%(autonumber)06d.%(ext)s"), "--", playlist.url,
            ],
            cancel, log,
        )
    except DownloadError as exc:
        failure = exc
    tracks = []
    seen = []
    for metadata in sorted(directory.glob("*.info.json")):
        prefix = metadata.name.removesuffix(".info.json")
        if not prefix.isdecimal():
            continue
        data = json.loads(metadata.read_text(encoding="utf-8"))
        extension = data.get("ext", "")
        if not re.fullmatch(r"[a-zA-Z0-9]+", extension) or not data.get("id"):
            continue
        audio = directory / f"{prefix}.{extension}"
        if not audio.is_file() or not audio.stat().st_size:
            continue
        original_id = str(data["id"])
        images = [
            path for path in directory.glob(f"{prefix}.*")
            if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".avif"}
        ]
        title = data.get("track") or data.get("title") or original_id
        artist = playlist.artist or data.get("artist") or data.get("creator") or data.get("uploader") or ""
        seen.append(original_id)
        tracks.append(Track(
            audio, f"{playlist.source}:{original_id}", title, artist,
            float(data.get("duration") or 0), next(iter(sorted(images)), None),
        ))
    expected = Counter(expected_ids)
    actual = Counter(seen)
    if not tracks and failure:
        raise failure
    if not tracks or actual - expected:
        raise DownloadError("The playlist changed during download. Retry after checking the source.")
    if failure or actual != expected:
        message = f"Downloaded {len(seen)}/{len(expected_ids)} listed track(s). See the download log for source errors."
        if require_complete:
            raise DownloadError(message)
        return tracks, message
    return tracks, ""


def cover_bytes(source: str | Path | None) -> bytes | None:
    if not source:
        return None
    if isinstance(source, str) and source.startswith(("https://", "http://")):
        with requests.get(source, timeout=(5, 15), stream=True) as response:
            response.raise_for_status()
            data = BytesIO()
            for chunk in response.iter_content(64 * 1024):
                data.write(chunk)
                if data.tell() > 15 * 1024 * 1024:
                    raise ValueError("The cover exceeds 15 MB.")
            data.seek(0)
        image_source = data
    else:
        image_source = Path(source).expanduser()
    with Image.open(image_source) as picture:
        picture.thumbnail((1800, 1800))
        jpeg = BytesIO()
        picture.convert("RGB").save(jpeg, "JPEG", quality=90)
        return jpeg.getvalue()


def loudness(path: Path, targets: str, cancel) -> dict:
    output = command(
        [
            "ffmpeg", "-hide_banner", "-nostdin", "-i", str(path),
            "-map", "0:a:0", "-af",
            f"{targets}:print_format=json", "-f", "null", "-",
        ],
        cancel,
    )
    matches = re.findall(r'\{\s*"input_i".*?\}', output, re.DOTALL)
    if not matches:
        raise RuntimeError("FFmpeg did not report loudness statistics.")
    return json.loads(matches[-1])


def encode_track(
    track: Track, target: Path, number: int, playlist: Playlist, custom_cover: bytes | None,
    settings: Settings, cancel, log,
) -> None:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n", "-i", str(track.path),
            "-map", "0:a:0", "-map_metadata", "-1"]
    if settings.normalize:
        targets = f"loudnorm=I={settings.target_lufs}:TP={settings.target_peak}:LRA={settings.loudness_range}"
        stats = loudness(track.path, targets, cancel)
        measurements = [float(stats[key]) for key in ("input_i", "input_tp", "input_lra", "input_thresh")]
        offset = float(stats["target_offset"])
        if all(math.isfinite(value) for value in [*measurements, offset]):
            integrated, peak, loudness_range, threshold = measurements
            args += [
                "-af",
                f"{targets}:measured_I={integrated}:"
                f"measured_TP={peak}:measured_LRA={loudness_range}:measured_thresh={threshold}:"
                f"offset={offset}:linear=true",
                "-ar", "48000",
            ]
        else:
            log(f"{track.title}: no measurable loudness; audio level retained.")
    args += ["-c:a", "libmp3lame", "-q:a", "2", str(target)]
    command(args, cancel)
    if settings.normalize:
        measured = loudness(target, targets, cancel)
        integrated = float(measured["input_i"])
        peak = float(measured["input_tp"])
        if peak > settings.max_encoded_peak:
            raise RuntimeError(f"{track.title}: encoded peak {peak:.1f} dBTP exceeds {settings.max_encoded_peak:g} dBTP.")
        if math.isfinite(integrated):
            log(f"{track.title}: {integrated:.1f} LUFS, {peak:.1f} dBTP")
            if abs(integrated - settings.target_lufs) > settings.loudness_tolerance:
                raise RuntimeError(f"{track.title}: output is outside the {settings.loudness_tolerance:g} LU tolerance.")
    tags = ID3()
    for frame, value in (
        (TIT2, track.title), (TALB, playlist.album), (TPE1, track.artist), (TPE2, playlist.album_artist),
        (TDRC, playlist.year), (TCON, playlist.genre), (TRCK, str(number)),
    ):
        if value:
            tags.add(frame(encoding=3, text=[value]))
    tags.add(TXXX(encoding=3, desc=SOURCE_TAG, text=[track.source_id]))
    artwork = custom_cover
    if artwork is None and track.thumbnail:
        try:
            artwork = cover_bytes(track.thumbnail)
        except (OSError, ValueError) as exc:
            log(f"{track.title}: source artwork could not be read ({exc}).")
    if artwork:
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=artwork))
    tags.save(target, v2_version=3)
    result = MP3(target)
    if result.info.length <= 0 or any(result.tags.get(frame.HashKey) != frame for frame in tags.values()):
        raise RuntimeError(f"{track.title}: final MP3 metadata verification failed.")
