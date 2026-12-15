"""CLI for playlist batches, one-off downloads, and workflow checks."""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from pathlib import Path

from .jobs import ACTIVE, Job
from .settings import Mode, Playlist, PlaylistDocument, data_home, read_settings


def parser() -> argparse.ArgumentParser:
    arguments = argparse.ArgumentParser(description=__doc__)
    source = arguments.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path, help="Read a different TOML playlist file.")
    source.add_argument("--url", help="Download a single YouTube or SoundCloud playlist.")
    arguments.add_argument("--row", type=int, help="Run a single row from the TOML file (starting at 1).")
    arguments.add_argument("--album")
    arguments.add_argument("--album-artist")
    arguments.add_argument("--artist", help="Override the artist on every track in the selected playlist.")
    arguments.add_argument("--year")
    arguments.add_argument("--genre")
    arguments.add_argument("--cover", help="Album cover URL or local image.")
    arguments.add_argument("--mode", choices=list(Mode), help="Override the mode of the selected playlist.")
    arguments.add_argument("--target", help="Choose the album identifier shown in a previous conflict.")
    arguments.add_argument("--confirm-replace", action="store_true", help="Allow replacement for this run.")
    arguments.add_argument("--publish", action=argparse.BooleanOptionalAction, default=None)
    arguments.add_argument("--normalize", action=argparse.BooleanOptionalAction, default=None)
    arguments.add_argument("--output-dir")
    arguments.add_argument("--verbose", action="store_true", help="Stream raw yt-dlp output.")
    action = arguments.add_mutually_exclusive_group()
    action.add_argument("--test-workflow", nargs="?", const="sample", choices=("sample", "playlist"),
                        help="Run a workflow diagnostic with sample audio or one selected playlist.")
    action.add_argument("--scan-only", action="store_true", help="Request a Jellyfin scan without downloading.")
    return arguments


def select_playlists(args, home):
    overrides = {
        key: value for key in ("album", "album_artist", "artist", "year", "genre", "cover", "mode", "target")
        if (value := getattr(args, key)) is not None
    }
    if args.url:
        if args.row is not None:
            raise ValueError("--row applies to TOML files.")
        return [(1, Playlist.parse({"url": args.url, **overrides}))]
    document = PlaylistDocument(args.file or home / "playlists.toml")
    if args.file and not document.path.is_file():
        raise ValueError(f"TOML file not found: {document.path}")
    playlists = document.parse(document.text())
    if args.row is not None:
        if not 1 <= args.row <= len(playlists):
            raise ValueError(f"Playlist row {args.row} does not exist.")
        values = {**vars(playlists[args.row - 1]), **overrides}
        return [(args.row, Playlist.parse(values))]
    if overrides:
        raise ValueError("Select --url or --row to override playlist values.")
    return list(enumerate(playlists, 1))


def follow(job: Job, verbose: bool) -> int:
    print(f"Run {job.path.name} · logs: {job.path}", flush=True)
    last_progress = None
    result_count = 0
    position = 0
    while True:
        try:
            state = job.status()
            progress = (state.get("row"), state.get("album"), state["phase"])
            if progress != last_progress:
                row, album, phase = progress
                print(f"Playlist {row} · {album} · {phase}" if row else phase, flush=True)
                last_progress = progress
            for result in state["results"][result_count:]:
                print(f"Playlist {result['row']} · {result['album'] or 'Untitled'} · {result['message']}")
                print(f"  Added: {result['added']} · Already present: {result['skipped']}")
                for item in result["conflicts"]:
                    print(f"  Possible match: {item}")
                for target, label in result["candidates"].items():
                    print(f"  Candidate: {label} · --target {target!r}")
            result_count = len(state["results"])
            raw_log = job.path / "yt-dlp.log"
            if verbose and raw_log.exists():
                with raw_log.open("rb") as stream:
                    stream.seek(position)
                    print(stream.read().decode("utf-8", errors="replace"), end="", flush=True)
                    position = stream.tell()
            if state["status"] not in ACTIVE:
                if scan := state.get("scan"):
                    print(scan["message"])
                if state["status"] == "cancelled":
                    return 130
                return 0 if state["status"] == "completed" else 1
            time.sleep(0.35)
        except KeyboardInterrupt:
            job.request_cancel()
            print("Cancellation requested. Waiting for the current operation to stop.", flush=True)


def main() -> int:
    args = parser().parse_args()
    try:
        home = data_home()
        settings = read_settings(home)
        overrides = {key: getattr(args, key) for key in ("publish", "normalize", "output_dir")
                     if getattr(args, key) is not None}
        settings = replace(settings, **overrides)
        action = "run"
        entries = []
        if args.scan_only:
            action = "scan"
        elif args.test_workflow == "sample":
            action = "diagnostic"
        else:
            entries = select_playlists(args, home)
            if not entries:
                raise ValueError("Add a playlist in Streamlit or specify --url or --file.")
            if args.test_workflow == "playlist":
                if len(entries) != 1:
                    raise ValueError("Select one --row or --url for the playlist diagnostic.")
                action = "diagnostic-source"
            if action == "run" and not args.confirm_replace and any(
                item.mode == Mode.REPLACE for _, item in entries
            ):
                raise ValueError("Use --confirm-replace to replace an album in this run.")
        return follow(Job.launch(home, entries, settings, action), args.verbose)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
