"""Run the same download, publication, and diagnostic workflow for both entry points."""

from __future__ import annotations

import shutil
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout
from PIL import Image

from .jellyfin import Jellyfin
from .library import (
    Album, AmbiguousAlbum, Library, additions, matching_albums, name, read_track,
)
from .media import Cancelled, Track, check_cancel, command, cover_bytes, download, encode_track, inventory
from .settings import Mode, Playlist, Settings


@dataclass
class Result:
    row: int
    album: str
    status: str
    message: str
    added: int = 0
    skipped: int = 0
    conflicts: list[str] = field(default_factory=list)
    candidates: dict[str, str] = field(default_factory=dict)
    destination: str = ""


def publish_album(
    library: Library, playlist: Playlist, album: Album | None, tracks: list[Track],
    settings: Settings, row: int, cancel, events,
) -> Result:
    target = album.path if album else library.new_path(playlist)
    initial_count = 0
    skipped = 0
    conflicts = []
    append = album is not None and playlist.mode == Mode.ADD
    if album:
        library.validate_existing(album, playlist)
    if append:
        tracks, skipped, conflicts = additions(tracks, album.tracks)
        initial_count = max((track.number for track in album.tracks), default=0)
    if not tracks:
        message = "Matches need review." if conflicts else "All tracks are already present."
        return Result(row, playlist.album, "conflict" if conflicts else "skipped", message,
                      skipped=skipped, conflicts=conflicts, destination=str(target))
    stage = Path(tempfile.mkdtemp(prefix="album-", dir=library.stage))
    try:
        candidate = stage / "ready"
        if append:
            shutil.copytree(target, candidate, symlinks=True)
        else:
            candidate.mkdir()
        check_cancel(cancel)
        artwork = cover_bytes(playlist.cover)
        for index, track in enumerate(tracks, 1):
            number = initial_count + index
            filename = f"{number:03d} - {name(track.title)}.mp3"
            while (candidate / filename).exists():
                filename = f"{number:03d} - {name(track.title)}-{uuid4().hex[:8]}.mp3"
            events.progress(f"Preparing track {index}/{len(tracks)} · {track.title}")
            encode_track(track, candidate / filename, number, playlist, artwork, settings, cancel, events.log)
        folder_cover = any((candidate / basename).exists() for basename in ("cover.jpg", "folder.jpg", "folder.png"))
        if artwork and (not append or not folder_cover):
            (candidate / "cover.jpg").write_bytes(artwork)
        events.progress("Publishing verified files")
        library.publish(target, candidate, album is not None, cancel, events.log)
    finally:
        if not (stage / "transaction.json").exists() and stage.exists():
            try:
                shutil.rmtree(stage)
            except OSError as exc:
                events.log(f"Could not remove staging files at {stage}: {exc}")
    return Result(row, playlist.album, "published" if not conflicts else "partial",
                  "Published album." if not conflicts else "Published new tracks; matches need review.",
                  len(tracks), skipped, conflicts, destination=str(target))


def process_playlist(
    library: Library, row: int, playlist: Playlist, settings: Settings, cancel, events,
) -> Result:
    def find_album() -> Album | None:
        events.progress("Checking the album destination")
        return library.find(playlist, matching_albums(library.root, cancel))

    album = find_album() if playlist.album else None
    if album and playlist.mode == Mode.CREATE:
        return Result(row, playlist.album, "exists", "Download skipped: the album already exists.")
    if playlist.album and not album:
        library.new_path(playlist)
    events.progress("Reading the source playlist")
    listing = inventory(playlist, settings, cancel)
    if not playlist.album:
        playlist = replace(playlist, album=listing.album)
        events.begin(row, playlist.album)
        album = find_album()
        if album and playlist.mode == Mode.CREATE:
            return Result(row, playlist.album, "exists", "Download skipped: the album already exists.")
        if not album:
            library.new_path(playlist)
    if album:
        library.validate_existing(album, playlist)
    if album and playlist.mode == Mode.ADD:
        ids = {track.source_id for track in album.tracks}
        if all(f"{playlist.source}:{identifier}" in ids for identifier in listing.ids):
            return Result(row, playlist.album, "skipped", "All tracks are already present.", skipped=len(listing.ids))
    with tempfile.TemporaryDirectory(prefix="download-") as directory:
        events.progress(f"Downloading {len(listing.ids)} track(s)")
        tracks, warning = download(
            playlist, settings, listing, Path(directory), cancel, events.raw,
            require_complete=playlist.mode == Mode.REPLACE,
        )
        result = publish_album(library, playlist, album, tracks, settings, row, cancel, events)
        if warning:
            result.status = "partial"
            result.message = f"{result.message} {warning}"
        return result


def run(
    playlists: list[tuple[int, Playlist]], settings: Settings, cancel, events, action: str = "run",
) -> str:
    if action == "scan":
        check_cancel(cancel)
        events.started()
        events.progress("Requesting a Jellyfin scan")
        Jellyfin(settings.jellyfin_url, settings.jellyfin_api_key).scan()
        events.scan("requested", "Jellyfin accepted the scan request.")
        return "completed"
    jellyfin = Jellyfin(settings.jellyfin_url, settings.jellyfin_api_key) if settings.publish else None
    library = Library(settings)
    lock = FileLock(str(library.root / ".playlist-downloader.lock"), timeout=0.25)
    events.progress("Waiting for access to the music destination")
    while True:
        check_cancel(cancel)
        try:
            lock.acquire()
            break
        except Timeout:
            continue
    published = False
    errors = False
    stopped = False
    try:
        check_cancel(cancel)
        events.started()
        library.recover(events.log)
        if action in {"diagnostic", "diagnostic-source"}:
            diagnostic(library, settings, jellyfin, playlists if action == "diagnostic-source" else [], cancel, events)
            return "completed"
        for row, playlist in playlists:
            events.begin(row, playlist.album or playlist.url)
            try:
                check_cancel(cancel)
                result = process_playlist(library, row, playlist, settings, cancel, events)
            except Cancelled:
                result = Result(row, playlist.album or playlist.url, "cancelled", "Cancelled.")
                stopped = True
            except AmbiguousAlbum as exc:
                if playlist.mode == Mode.CREATE:
                    result = Result(row, exc.album, "exists", "Download skipped: matching albums already exist.",
                                    candidates=exc.candidates)
                else:
                    result = Result(row, exc.album, "conflict", str(exc), candidates=exc.candidates)
            except Exception as exc:
                result = Result(row, playlist.album or playlist.url, "failed", str(exc))
            events.result(result)
            published |= result.added > 0
            errors |= result.status in {"failed", "partial", "conflict"}
            if stopped:
                break
        if published and jellyfin:
            try:
                events.progress("Requesting a Jellyfin scan")
                jellyfin.scan()
                events.scan("requested", "Jellyfin accepted the scan request.")
            except (OSError, RuntimeError, ValueError) as exc:
                events.scan("failed", str(exc))
                errors = True
    finally:
        lock.release()
    if stopped:
        return "cancelled"
    return "completed with issues" if errors else "completed"


def diagnostic(library, settings, jellyfin, inputs, cancel, events) -> None:
    """Run isolated create, append, and replace checks against the real destination."""
    identifier = uuid4().hex[:12]
    playlist = Playlist("https://www.youtube.com/playlist?list=diagnostic",
                        album=f"Workflow test {identifier}", album_artist="Playlist Downloader Tests")
    target = library.new_path(playlist)
    events.begin(1, playlist.album)
    owned = False
    failure = None
    expected_artwork = None
    try:
        with tempfile.TemporaryDirectory(prefix="playlist-diagnostic-") as directory:
            path = Path(directory)
            tracks = []
            if inputs:
                source = inputs[0][1]
                events.progress("Downloading the selected TOML playlist")
                listing = inventory(source, settings, cancel)
                tracks, _ = download(source, settings, listing, path, cancel, events.raw, max_tracks=2)
            while len(tracks) < 2:
                number = len(tracks) + 1
                audio = path / f"diagnostic-{number}.wav"
                command(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
                         "-i", f"sine=frequency={330 * number}:duration=3", str(audio)], cancel)
                tracks.append(Track(audio, f"test:{identifier}-{number}", f"Test track {number}", "Test artist", 3))
            tracks = [
                replace(track, title=f"Test track {index}", source_id=f"diagnostic:{identifier}:{index}")
                for index, track in enumerate(tracks, 1)
            ]
            artwork = path / "test.jpg"
            Image.new("RGB", (64, 64), "#305471").save(artwork)
            expected_artwork = cover_bytes(artwork)
            playlist = replace(playlist, cover=str(artwork), genre="Diagnostic", year="2026")

            def verify(expected: list[Track]) -> None:
                results = [read_track(file) for file in sorted(target.glob("*.mp3"))]
                if len(results) != len(expected) or any(
                    result is None or result.title != track.title or result.album != playlist.album
                    or result.artist != track.artist or result.number != index
                    for index, (result, track) in enumerate(zip(results, expected), 1)
                ):
                    raise RuntimeError("Published files did not match the expected tags and track order.")
                if not (target / "cover.jpg").is_file():
                    raise RuntimeError("The published cover is missing.")

            def verify_index(expected: list[Track]) -> None:
                if jellyfin:
                    events.progress("Requesting a Jellyfin scan")
                    jellyfin.scan()
                    events.scan("requested", "Jellyfin accepted the scan request.")
                    events.progress("Checking Jellyfin indexing")
                    jellyfin.wait_for_album(playlist.album, {track.title for track in expected}, cancel)

            events.progress("Testing create")
            result = publish_album(library, playlist, None, tracks[:1], settings, 1, cancel, events)
            owned = result.destination == str(target)
            verify(tracks[:1])
            events.log("Create and metadata checks passed.")
            events.progress("Testing duplicate create")
            duplicate = process_playlist(library, 1, playlist, settings, cancel, events)
            if duplicate.status != "exists":
                raise RuntimeError("Duplicate create was not skipped.")
            events.log("Duplicate create was skipped.")
            events.progress("Testing add missing tracks")
            albums = matching_albums(library.root, cancel)
            album = library.find(playlist, albums)
            publish_album(library, replace(playlist, mode=Mode.ADD), album, tracks, settings, 1, cancel, events)
            verify(tracks)
            verify_index(tracks)
            events.log("Add and indexing checks passed." if jellyfin else "Add check passed.")
            events.progress("Testing replace album")
            album = library.find(playlist, matching_albums(library.root, cancel))
            publish_album(library, replace(playlist, mode=Mode.REPLACE), album, tracks[1:], settings, 1, cancel, events)
            verify(tracks[1:])
            verify_index(tracks[1:])
            events.log("Replace check passed.")
    except Exception as exc:
        failure = exc
    finally:
        if owned:
            events.progress("Removing the diagnostic album")
            try:
                if target.resolve() != target:
                    raise RuntimeError(f"The diagnostic directory moved: {target}")
                for path in target.glob("*.mp3"):
                    track = read_track(path) if path.resolve() == path else None
                    if track and track.source_id.startswith(f"diagnostic:{identifier}:"):
                        path.unlink()
                cover = target / "cover.jpg"
                if cover.is_file() and cover.resolve() == cover and cover.read_bytes() == expected_artwork:
                    cover.unlink()
                try:
                    target.rmdir()
                    target.parent.rmdir()
                except OSError:
                    if target.exists():
                        raise RuntimeError(f"Unrecognized files remain in {target}.")
                if jellyfin:
                    events.progress("Scanning after diagnostic cleanup")
                    jellyfin.scan()
                    jellyfin.wait_for_album(playlist.album, set(), threading.Event())
                    events.scan("verified", "Jellyfin indexed the test tracks and then removed the test album.")
            except Exception as exc:
                events.log(f"Diagnostic cleanup failed for {target}: {exc}")
                if failure is None:
                    failure = exc
    if failure:
        raise failure
    events.result(Result(1, playlist.album, "passed", "Workflow checks passed; the diagnostic album was removed."))
