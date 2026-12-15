"""Streamlit interface for playlist batches and Jellyfin publishing."""

from __future__ import annotations

import re
from dataclasses import asdict, fields, replace
from datetime import datetime

import pandas as pd
import streamlit as st
import tomlkit
from filelock import Timeout

from yt_dlp_playlists_downloader.jobs import ACTIVE, Job
from yt_dlp_playlists_downloader.settings import (
    Mode, Playlist, PlaylistDocument, Settings, data_home, read_settings, write_settings,
)

HOME = data_home()
DOCUMENT = PlaylistDocument(HOME / "playlists.toml")
HOME.mkdir(parents=True, exist_ok=True)
MODE_LABELS = {
    Mode.CREATE: "Create if absent",
    Mode.ADD: "Add missing tracks",
    Mode.REPLACE: "Replace album",
}
LABELS = {
    "url": "Playlist URL", "album": "Album", "album_artist": "Album artist",
    "artist": "Track artist override", "year": "Year", "genre": "Genre", "cover": "Cover URL or path",
}
ENTRY_KEYS = [field.name for field in fields(Playlist)]
EDITOR_COLUMNS = [*ENTRY_KEYS, "_original"]


def new_rows(entries: list[Playlist], from_file: bool = False) -> list[dict]:
    return [{**asdict(entry), "_original": str(index) if from_file else ""} for index, entry in enumerate(entries)]


def set_editor(revision: str, rows: list[dict]) -> None:
    st.session_state.revision = revision
    st.session_state.rows = rows
    st.session_state.editor_version = st.session_state.get("editor_version", 0) + 1


def editor_changes(key: str) -> bool:
    state = st.session_state.get(key, {})
    return any(state.get(field) for field in ("edited_rows", "added_rows", "deleted_rows"))


def decode_rows(rows: list[dict]) -> tuple[list[Playlist], list[int | None]]:
    entries = []
    indices = []
    for index, row in enumerate(rows, 1):
        if not any(row[key] for key in LABELS):
            continue
        try:
            values = {key: row[key] for key in ENTRY_KEYS}
            values["mode"] = values["mode"] or Mode.CREATE
            entries.append(Playlist.parse(values))
        except ValueError as exc:
            raise ValueError(f"Playlist {index}: {exc}") from exc
        indices.append(int(row["_original"]) if row["_original"] else None)
    return entries, indices


def launch(entries, settings, action="run") -> None:
    st.session_state.focus_job = Job.launch(HOME, entries, settings, action).path.name


@st.fragment(run_every=2)
def playlists_panel() -> None:
    settings = read_settings(HOME)
    try:
        DOCUMENT.initialize()
        disk = DOCUMENT.text()
        entries = DOCUMENT.parse(disk)
        file_error = ""
    except (ValueError, OSError, Timeout, tomlkit.exceptions.ParseError) as exc:
        disk, entries, file_error = "", [], str(exc)
    if "revision" not in st.session_state:
        set_editor(disk, new_rows(entries, from_file=True))
    current_key = f"playlist_editor_{st.session_state.editor_version}"
    dirty = editor_changes(current_key) or st.session_state.rows != new_rows(
        DOCUMENT.parse(st.session_state.revision), from_file=True
    )
    conflict = not file_error and disk != st.session_state.revision and dirty
    if not file_error and disk != st.session_state.revision and not dirty:
        set_editor(disk, new_rows(entries, from_file=True))
    if file_error:
        st.error(f"Cannot read the latest playlist file. Showing the last valid table. {file_error}")
    if conflict:
        st.warning("The TOML file changed while you were editing. Save a copy of your draft or reload the file.")
    st.caption(str(DOCUMENT.path))
    editor_key = f"playlist_editor_{st.session_state.editor_version}"
    frame = pd.DataFrame(st.session_state.rows, columns=EDITOR_COLUMNS, dtype="string")
    column_config = {key: st.column_config.TextColumn(label) for key, label in LABELS.items()}
    column_config["mode"] = st.column_config.SelectboxColumn("Mode", options=list(MODE_LABELS), default=Mode.CREATE)
    column_config["_original"] = None
    column_config["target"] = None
    edited = st.data_editor(
        frame, hide_index=True, num_rows="dynamic", key=editor_key, width="stretch",
        column_config=column_config, disabled=["_original", "target"],
    ).fillna("").to_dict("records")
    if conflict or file_error:
        snapshot = [{key: value for key, value in row.items() if key != "_original" and value} for row in edited]
        st.download_button("Download draft TOML", tomlkit.dumps({"playlists": snapshot}), "playlist-draft.toml")
        if not file_error and st.button("Reload file"):
            set_editor(disk, new_rows(entries, from_file=True))
            st.rerun()

    with st.expander("Add playlist links or import TOML"):
        pasted = st.text_area("Playlist URLs", placeholder="Paste one or more playlist links")
        upload = st.file_uploader("Playlist file", type=["toml"])
        if st.button("Add to table"):
            try:
                imported = [Playlist.parse({"url": value}) for value in pasted.split()]
                if upload:
                    imported.extend(DOCUMENT.parse(upload.getvalue().decode("utf-8-sig")))
                if imported:
                    set_editor(st.session_state.revision, [*edited, *new_rows(imported)])
                    st.rerun()
            except (ValueError, tomlkit.exceptions.ParseError) as exc:
                st.error(str(exc))

    first, second = st.columns(2)
    chosen_row = first.number_input("Playlist row (0 for all)", min_value=0, step=1)
    mode_help = " · ".join(f"{mode}: {label}" for mode, label in MODE_LABELS.items())
    second.caption(mode_help)
    has_replace = any(row["mode"] == Mode.REPLACE for row in edited)
    confirm = st.checkbox("Confirm any selected album replacements for this run", key=f"confirm_{editor_key}") if has_replace else False
    first, second = st.columns(2)
    save = first.button("Save changes", disabled=bool(file_error or conflict))
    start = second.button("Start", type="primary", disabled=bool(file_error or conflict))
    if save or start:
        try:
            entries, indices = decode_rows(edited)
            rows = list(enumerate(entries, 1))
            selection = [(index, entry) for index, entry in rows if chosen_row in (0, index)]
            if start and not selection:
                raise ValueError("Select a playlist row to start.")
            if start and not confirm and any(entry.mode == Mode.REPLACE for _, entry in selection):
                raise ValueError("Confirm replacement for this run.")
            saved = DOCUMENT.save(st.session_state.revision, entries, indices)
            set_editor(saved, new_rows(entries, from_file=True))
            if start:
                launch(selection, settings)
            st.rerun()
        except (ValueError, OSError, Timeout) as exc:
            st.error(str(exc))


def settings_panel(settings: Settings) -> None:
    with st.form("settings"):
        output = st.text_input("Local output directory", value=settings.output_dir)
        normalize = st.toggle("Normalize audio", value=settings.normalize)
        publish = st.toggle("Publish to Jellyfin", value=settings.publish)
        with st.expander("Connection and file settings"):
            jellyfin_url = st.text_input("Jellyfin server URL", value=settings.jellyfin_url)
            music = st.text_input("Jellyfin music directory", value=settings.jellyfin_music_dir)
            stage = st.text_input("Jellyfin staging directory (optional)", value=settings.staging_dir)
            cookies = st.text_input("yt-dlp cookies file (optional)", value=settings.cookies_file)
            st.caption("Set JELLYFIN_API_KEY in the application environment for Jellyfin requests.")
        if st.form_submit_button("Save settings"):
            try:
                write_settings(HOME, Settings(output, publish, normalize, jellyfin_url, music, stage, cookies))
                st.success("Settings saved.")
            except (ValueError, OSError, Timeout) as exc:
                st.error(str(exc))


@st.fragment(run_every=2)
def runs_panel() -> None:
    jobs = Job.recent(HOME)
    if not jobs:
        return
    labels = {}
    for job in jobs:
        state = job.status(check_worker=False)
        created = datetime.fromtimestamp(state["created"]).strftime("%b %d %H:%M:%S")
        labels[job.path.name] = f"{created} · {state['action']} · {job.path.name[:7]}"
    focus = st.session_state.get("focus_job", jobs[0].path.name)
    options = list(labels)
    selected = st.selectbox("Run history", options, index=options.index(focus) if focus in options else 0,
                            format_func=labels.__getitem__, key=f"history_{focus}")
    job = next(item for item in jobs if item.path.name == selected)
    state = job.status()
    st.write(f"**{state['status'].capitalize()}** · {state['phase']}")
    if state["status"] in ACTIVE:
        if state.get("row"):
            st.caption(f"Playlist {state['row']} · {state['album']}")
        if job.is_set():
            st.caption("Cancellation requested")
        elif st.button("Cancel run", key=f"cancel_{selected}"):
            job.request_cancel()
            st.rerun()
    if scan := state.get("scan"):
        (st.error if scan["status"] == "failed" else st.info)(scan["message"])
    snapshot = job.request()
    batch = dict(snapshot["playlists"])
    for result in state["results"]:
        row = result["row"]
        row_key = f"{selected}_{row}"
        with st.expander(f"Playlist {row} · {result['album'] or 'Untitled'} · {result['status']}"):
            st.write(result["message"])
            st.caption(f"Added {result['added']} · Already present {result['skipped']}")
            if result["conflicts"]:
                st.warning("Possible matches: " + ", ".join(result["conflicts"]))
            if row in batch and snapshot["action"] == "run":
                previous = Playlist(**batch[row])
                retry_mode = st.selectbox(
                    "Mode for retry", list(MODE_LABELS), format_func=MODE_LABELS.__getitem__,
                    index=list(MODE_LABELS).index(previous.mode), key=f"retry_mode_{row_key}",
                )
                candidates = result["candidates"]
                target = st.selectbox("Destination album", list(candidates), format_func=candidates.__getitem__,
                                      key=f"retry_target_{row_key}") if candidates else previous.target
                label = "Replace album and retry" if retry_mode == Mode.REPLACE else "Retry playlist"
                if st.button(label, key=f"retry_{row_key}", disabled=state["status"] in ACTIVE):
                    try:
                        launch([(row, replace(previous, mode=retry_mode, target=target or ""))], Settings(**snapshot["settings"]))
                        st.rerun()
                    except (OSError, ValueError) as exc:
                        st.error(str(exc))
    if raw := job.log_tail("yt-dlp.log"):
        if state["status"] in ACTIVE and state["phase"].startswith("Downloading"):
            percentages = re.findall(r"\[download\]\s+([0-9.]+)%", raw)
            if percentages:
                st.progress(min(100, int(float(percentages[-1]))), text="Current download")
        with st.expander("Raw yt-dlp logs"):
            st.code(raw, language=None, wrap_lines=True)
    if log := job.log_tail("workflow.log"):
        with st.expander("Workflow log"):
            st.code(log, language=None, wrap_lines=True)


def diagnostic_panel(settings: Settings) -> None:
    source = st.radio("Test audio", ["Sample tracks", "Playlist from saved TOML"], horizontal=True)
    try:
        entries = DOCUMENT.parse(DOCUMENT.text()) if source == "Playlist from saved TOML" else []
    except (OSError, ValueError, tomlkit.exceptions.ParseError) as exc:
        st.error(str(exc))
        entries = []
    selected = None
    if entries:
        selected = st.selectbox("Playlist", range(len(entries)),
                                format_func=lambda index: entries[index].album or entries[index].url)
    st.caption("The diagnostic follows the saved publication setting and removes its test album afterward.")
    if st.button("Test workflow", disabled=source != "Sample tracks" and selected is None):
        try:
            if selected is None:
                launch([], settings, "diagnostic")
            else:
                launch([(selected + 1, entries[selected])], settings, "diagnostic-source")
            st.rerun()
        except (ValueError, OSError) as exc:
            st.error(str(exc))
    if st.button("Request Jellyfin scan", disabled=not settings.jellyfin_url):
        try:
            launch([], settings, "scan")
            st.rerun()
        except (ValueError, OSError) as exc:
            st.error(str(exc))


def main() -> None:
    st.set_page_config(page_title="Playlist Downloader", layout="wide")
    st.title("Playlist Downloader")
    try:
        settings = read_settings(HOME)
    except (OSError, ValueError, tomlkit.exceptions.ParseError) as exc:
        st.error(f"Settings error: {exc}")
        return
    playlists, activity, options, diagnostic = st.tabs(["Playlists", "Activity", "Settings", "Diagnostics"])
    with playlists:
        playlists_panel()
    with activity:
        runs_panel()
    with options:
        settings_panel(settings)
    with diagnostic:
        diagnostic_panel(settings)


main()
