"""Streamlit interface for playlist batches and Jellyfin publishing."""

from __future__ import annotations

import re
from dataclasses import asdict, fields, replace
from datetime import UTC, datetime, time
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
import tomlkit
from filelock import Timeout

from yt_dlp_playlists_downloader.jellyfin import Jellyfin
from yt_dlp_playlists_downloader.jobs import ACTIVE, Job, TaskRun
from yt_dlp_playlists_downloader.library import check_music_directory
from yt_dlp_playlists_downloader.schedules import WEEKDAYS, Schedule, ScheduledTask, TaskStore
from yt_dlp_playlists_downloader.settings import (
    NORMALIZATION_LIMITS, Mode, Playlist, PlaylistDocument, Settings, data_home, read_settings, write_settings,
)

HOME = data_home()
DOCUMENT = PlaylistDocument(HOME / "playlists.toml")
TASKS = TaskStore(HOME)
HOME.mkdir(parents=True, exist_ok=True)
MODE_LABELS = {
    Mode.CREATE: "Create if absent",
    Mode.ADD: "Add missing tracks",
    Mode.REPLACE: "Replace album",
}
SCHEDULE_ZONES = {
    "UTC": "UTC", "America/Los_Angeles": "Los Angeles (Pacific)",
    "America/Denver": "Denver (Mountain)", "America/Chicago": "Chicago (Central)",
    "America/New_York": "New York (Eastern)", "America/Sao_Paulo": "São Paulo",
    "Europe/London": "London", "Europe/Paris": "Paris", "Africa/Johannesburg": "Johannesburg",
    "Asia/Dubai": "Dubai", "Asia/Kolkata": "Kolkata", "Asia/Singapore": "Singapore",
    "Asia/Tokyo": "Tokyo", "Australia/Sydney": "Sydney", "Pacific/Auckland": "Auckland",
}
LABELS = {
    "url": "Playlist URL", "album": "Album", "album_artist": "Album artist",
    "artist": "Track artist override", "year": "Year", "genre": "Genre", "cover": "Cover URL or path",
}
COLUMN_HELP = {
    "url": "The YouTube or SoundCloud playlist to download.",
    "album": "Album tag for every track. A blank value uses the source playlist title.",
    "album_artist": "Optional album-level artist. Each track keeps its own artist.",
    "artist": "Optional artist override for all tracks in this playlist.",
    "year": "Optional four-digit release year.",
    "genre": "Optional genre for every track in this album.",
    "cover": "Optional image URL or filesystem path visible to the app.",
}
NORMALIZATION_INPUTS = {
    "target_lufs": ("Target loudness (LUFS)", "Average perceived loudness to aim for."),
    "target_peak": ("Target true peak (dBTP)", "Peak ceiling applied during normalization, before MP3 encoding."),
    "loudness_range": ("Target loudness range (LU)", "Target difference between quieter and louder parts of a track."),
    "max_encoded_peak": ("Maximum encoded peak (dBTP)", "Highest accepted true peak measured on the finished MP3."),
    "loudness_tolerance": ("Loudness tolerance (LU)", "Allowed difference from the target loudness on the finished MP3."),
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


def decode_rows(
    rows: list[dict], *, default_mode: Mode = Mode.CREATE,
) -> tuple[list[Playlist], list[int | None]]:
    entries = []
    indices = []
    for index, row in enumerate(rows, 1):
        if not any(row[key] for key in LABELS):
            continue
        try:
            values = {key: row[key] for key in ENTRY_KEYS}
            values["mode"] = values["mode"] or default_mode
            entries.append(Playlist.parse(values))
        except ValueError as exc:
            raise ValueError(f"Playlist {index}: {exc}") from exc
        indices.append(int(row["_original"]) if row["_original"] else None)
    return entries, indices


def playlist_editor(rows: list[dict], widget_key: str, *, default_mode: Mode = Mode.CREATE) -> list[dict]:
    frame = pd.DataFrame(rows, columns=EDITOR_COLUMNS, dtype="string")
    column_config = {
        key: st.column_config.TextColumn(label, help=COLUMN_HELP[key]) for key, label in LABELS.items()
    }
    column_config["mode"] = st.column_config.SelectboxColumn("Mode", options=list(MODE_LABELS), default=default_mode)
    column_config["_original"] = None
    column_config["target"] = None
    edited = st.data_editor(
        frame, hide_index=True, num_rows="dynamic", key=widget_key, width="stretch",
        column_config=column_config, disabled=["_original", "target"],
    )
    # Streamlit can return Arrow null columns for fields left blank on newly added rows.
    return [
        {key: "" if pd.isna(value) else value for key, value in row.items()}
        for row in edited.to_dict("records")
    ]


def launch(entries, settings, action="run", *, task: TaskRun | None = None) -> None:
    job = Job.launch(HOME, entries, settings, action, require_idle=action == "run", task=task)
    announce_launch(job)


def announce_launch(job: Job) -> None:
    st.session_state.focus_job = job.path.name
    st.session_state.action_notice = (
        f"Run {job.path.name[:7]} launched. See Activity for details.", ":material/check_circle:",
    )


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
    edited = playlist_editor(st.session_state.rows, editor_key)
    if conflict or file_error:
        snapshot = [{key: value for key, value in row.items() if key != "_original" and value} for row in edited]
        st.download_button("Download draft TOML", tomlkit.dumps({"playlists": snapshot}), "playlist-draft.toml")
        if not file_error and st.button("Reload file"):
            set_editor(disk, new_rows(entries, from_file=True))
            st.rerun()

    with st.expander("Add playlist links or import TOML"):
        pasted = st.text_area("Playlist URLs", placeholder="Paste one or more playlist links",
                              help="Paste one YouTube or SoundCloud playlist URL per line.")
        upload = st.file_uploader("Playlist file", type=["toml"],
                                 help="Import playlist rows and metadata from a TOML file.")
        if st.button("Add to table"):
            try:
                imported = [Playlist.parse({"url": value}) for value in pasted.split()]
                if upload:
                    imported.extend(DOCUMENT.parse(upload.getvalue().decode("utf-8-sig")))
                if imported:
                    set_editor(st.session_state.revision, [*edited, *new_rows(imported)])
                    st.session_state.action_notice = (
                        f"Added {len(imported)} playlist(s) to the table.", ":material/check_circle:",
                    )
                    st.rerun()
            except (ValueError, tomlkit.exceptions.ParseError) as exc:
                st.toast(str(exc), icon=":material/error:")

    has_replace = any(row["mode"] == Mode.REPLACE for row in edited)
    confirm = st.checkbox(
        "Confirm any selected album replacements for this run", key=f"confirm_{editor_key}",
        help="Allows the selected playlists in Replace mode to swap their complete albums.",
    ) if has_replace else False
    active_job = Job.active(HOME)
    stopping = active_job is not None and active_job.is_set()
    selection_column, save_column, start_column, stop_column = st.columns([3, 1, 1, 1], vertical_alignment="bottom")
    chosen_row = selection_column.number_input(
        "Row to download (0 for all)", min_value=0, step=1,
        help="Use 0 for the whole table, or enter a row number starting at 1 to download just that playlist.",
    )
    save = save_column.button("Save changes", width="stretch", disabled=bool(file_error or conflict),
                              help="Write table edits to the TOML file.")
    start = start_column.button(
        "Start", type="primary", width="stretch", disabled=bool(file_error or conflict or active_job),
        help="Save the table and download the selected playlists when there is no active run.",
    )
    run_id = active_job.path.name if active_job else ""
    stop = stop_column.button(
        "Stop", key=f"stop_run_{run_id}", width="stretch", disabled=not active_job or stopping,
        help="Request cancellation of the active run. You can start again after it stops.",
    )
    if active_job:
        st.caption(f"Run {run_id[:7]} {'is stopping' if stopping else 'is active'}. See Activity for details.")
    if stop and active_job:
        try:
            if active_job.status()["status"] in ACTIVE:
                active_job.request_cancel()
                st.session_state.focus_job = run_id
                st.session_state.action_notice = (
                    f"Stop requested for run {run_id[:7]}. See Activity for details.", ":material/stop_circle:",
                )
            st.rerun()
        except FileNotFoundError:
            st.rerun()
        except (OSError, Timeout) as exc:
            st.toast(f"Could not stop run {run_id[:7]}: {exc}", icon=":material/error:")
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
            else:
                st.session_state.action_notice = ("Playlist changes saved.", ":material/check_circle:")
            st.rerun()
        except (ValueError, OSError, Timeout) as exc:
            st.toast(str(exc), icon=":material/error:")


def reset_normalization() -> None:
    defaults = Settings("")
    for key in NORMALIZATION_INPUTS:
        st.session_state[f"normalization_{key}"] = getattr(defaults, key)


@st.fragment(run_every=5)
def task_status(task: ScheduledTask) -> None:
    try:
        state = TASKS.state(task.id)
        now = datetime.now(UTC)
        due = task.schedule.latest(now)
        last_due = datetime.fromisoformat(state["last_due"]) if state.get("last_due") else None
        zone = ZoneInfo(task.schedule.timezone)
        if not task.schedule.enabled:
            st.caption("Schedule paused.")
        elif due >= task.effective_from and (last_due is None or due > last_due):
            st.caption(f"Pending occurrence · {due.astimezone(zone):%a %d %b %H:%M %Z}")
        else:
            st.caption(f"Next scheduled run · {task.schedule.next(now).astimezone(zone):%a %d %b %H:%M %Z}")
        if state.get("error"):
            st.error(state["error"])
        if (job := Job.active(HOME, task_id=task.id)) is not None:
            st.caption(f"Run {job.path.name[:7]} is active. See Activity.")
        elif state.get("job_id"):
            try:
                status = Job(HOME / "jobs" / state["job_id"]).status()["status"]
                st.caption(f"Last scheduled run · {status.capitalize()}")
            except FileNotFoundError:
                st.caption("The last scheduled run's logs were removed.")
    except (OSError, ValueError) as exc:
        st.error(str(exc))


def scheduled_tasks_panel() -> None:
    tasks, errors = TASKS.catalogue()
    for path, error in errors.items():
        st.error(f"{path} · {error}")
    by_id = {task.id: task for task in tasks}
    if saved_id := st.session_state.pop("saved_task_id", None):
        st.session_state.selected_task = saved_id
    task_id = st.selectbox(
        "Scheduled task", [None, *by_id], key="selected_task",
        format_func=lambda value: "New task" if value is None else by_id[value].schedule.name,
    )
    task = by_id.get(task_id)
    if task:
        task_status(task)
        st.caption(str(TASKS.document(task.id).path))
    name = task.schedule.name if task else ""
    original = task.schedule if task else Schedule("New task", time(22), "Europe/Paris")
    revision = task.revision if task else ""
    key = f"task_{task_id or 'new'}_{sha256(revision.encode()).hexdigest()[:10]}"
    name = st.text_input("Task name", value=name, key=f"{key}_name")
    enabled = st.checkbox("Schedule enabled", value=original.enabled, key=f"{key}_enabled")
    cadence, hour, zone = st.columns(3)
    frequency = cadence.selectbox(
        "Cadence", ["Daily", "Weekly"], index=1 if original.weekdays else 0, key=f"{key}_cadence",
    )
    at = hour.time_input("Time", value=original.at, step=60, key=f"{key}_time")
    zone_ids = list(SCHEDULE_ZONES)
    if original.timezone not in SCHEDULE_ZONES:
        zone_ids.append(original.timezone)
    now = datetime.now(UTC)
    zone_labels = {}
    for zone_id in zone_ids:
        offset = now.astimezone(ZoneInfo(zone_id)).strftime("%z")
        zone_labels[zone_id] = f"{SCHEDULE_ZONES.get(zone_id, zone_id)} · UTC{offset[:3]}:{offset[3:]}"
    timezone = zone.selectbox(
        "Time zone", zone_ids, index=zone_ids.index(original.timezone), key=f"{key}_zone",
        format_func=zone_labels.__getitem__,
        help="Shows the current UTC offset. The task keeps its local time when daylight saving changes.",
    )
    weekdays = st.multiselect("Weekdays", WEEKDAYS, default=list(original.weekdays),
                              key=f"{key}_weekdays") if frequency == "Weekly" else []
    rows = playlist_editor(new_rows(task.playlists, from_file=True) if task else [],
                           f"{key}_editor", default_mode=Mode.ADD)
    if st.button("Save task", type="primary"):
        try:
            if frequency == "Weekly" and not weekdays:
                raise ValueError("Choose at least one weekday.")
            entries, indices = decode_rows(rows, default_mode=Mode.ADD)
            schedule = Schedule(name.strip(), at, timezone, enabled, tuple(day for day in WEEKDAYS if day in weekdays))
            selected = task_id or uuid4().hex
            TASKS.save(selected, schedule, entries, indices, expected=revision)
            st.session_state.saved_task_id = selected
            st.session_state.action_notice = ("Scheduled task saved.", ":material/check_circle:")
            st.rerun()
        except (ValueError, OSError, Timeout) as exc:
            st.toast(str(exc), icon=":material/error:")
    if task:
        pause, run_now = st.columns(2)
        if pause.button("Pause schedule" if original.enabled else "Resume schedule"):
            try:
                TASKS.set_enabled(task, not original.enabled)
                st.session_state.action_notice = (
                    "Schedule paused." if original.enabled else "Schedule resumed.", ":material/check_circle:",
                )
                st.rerun()
            except (ValueError, OSError, Timeout) as exc:
                st.toast(str(exc), icon=":material/error:")
        if run_now.button("Run now", help="Run the saved task once without changing its schedule."):
            try:
                announce_launch(TASKS.run_now(task.id))
                st.rerun()
            except (ValueError, OSError, Timeout) as exc:
                st.toast(str(exc), icon=":material/error:")


def settings_panel(settings: Settings) -> None:
    if st.session_state.pop("playlist_settings_saved", False):
        st.session_state.pop("jellyfin_key_input", None)
        st.toast("Settings saved.", icon=":material/check_circle:")
    with st.form("settings"):
        output = st.text_input("Local output directory", value=settings.output_dir,
                               help="Where finished albums go when Jellyfin publication is off.")
        normalize = st.toggle("Normalize audio", value=settings.normalize,
                              help="Apply loudness normalization to newly downloaded tracks.")
        with st.expander("Normalization settings"):
            normalization = {}
            for key, (label, help_text) in NORMALIZATION_INPUTS.items():
                widget_key = f"normalization_{key}"
                st.session_state.setdefault(widget_key, float(getattr(settings, key)))
                minimum, maximum = NORMALIZATION_LIMITS[key]
                normalization[key] = st.number_input(label, min_value=minimum, max_value=maximum,
                                                     step=0.1, key=widget_key, help=help_text)
            st.form_submit_button("Restore normalization defaults", on_click=reset_normalization,
                                  help="Reset the displayed numbers. Select Save settings to apply them.")
        publish = st.toggle("Publish to Jellyfin", value=settings.publish,
                            help="Copy finished albums to the Jellyfin music directory and request a library scan.")
        with st.expander("Jellyfin connection and filesystem"):
            jellyfin_url = st.text_input("Jellyfin server URL", value=settings.jellyfin_url,
                                        help="Base URL of your server, including any port or base path.")
            new_key = st.text_input(
                "Jellyfin API key", type="password", key="jellyfin_key_input",
                placeholder="Key saved" if settings.jellyfin_api_key else "Enter an API key",
                help="Enter a new key to replace the saved key. A blank field keeps the saved key "
                "or uses JELLYFIN_API_KEY if no key is saved.",
            )
            test_connection = st.form_submit_button("Test Jellyfin connection",
                                                    help="Read the music libraries and query their albums.")
            music = st.text_input(
                "Jellyfin music directory (absolute filesystem path)", value=settings.jellyfin_music_dir,
                help="The music folder as seen by this app. Use a mounted filesystem path for remote storage.",
            )
            test_directory = st.form_submit_button(
                "Test music directory access", help="Check that this app can list the folder and create and remove a test file.",
            )
            stage = st.text_input(
                "Jellyfin staging directory (optional)", value=settings.staging_dir,
                help="Temporary workspace for preparing verified albums before publication. "
                "Use the same filesystem as the music directory, outside the scanned library. "
                "Leave blank to use a sibling folder automatically.",
            )
        cookies = st.text_input("yt-dlp cookies file (optional)", value=settings.cookies_file,
                                help="Path to a cookies file yt-dlp should use for source requests.")
        save = st.form_submit_button("Save settings", type="primary", help="Apply these settings to future runs.")
    api_key = new_key.strip() or settings.jellyfin_api_key
    try:
        if test_connection:
            libraries = Jellyfin(jellyfin_url.strip(), api_key).music_libraries()
            if libraries:
                album_count = sum(count for _, count, _ in libraries)
                st.toast(
                    f"Connected to Jellyfin and read the music libraries. Album count is {album_count}.",
                    icon=":material/check_circle:",
                )
            else:
                st.toast("Connected to Jellyfin. No music libraries were found.", icon=":material/warning:")
        if test_directory:
            check_music_directory(music)
            st.toast("Read and write access confirmed for the music directory.", icon=":material/check_circle:")
        if save:
            write_settings(HOME, replace(
                settings, output_dir=output.strip(), normalize=normalize, publish=publish,
                jellyfin_url=jellyfin_url.strip(), jellyfin_music_dir=music.strip(),
                staging_dir=stage.strip(), cookies_file=cookies.strip(), jellyfin_api_key=api_key,
                **normalization,
            ))
            st.session_state.playlist_settings_saved = True
            st.rerun()
    except (ValueError, RuntimeError, OSError, Timeout) as exc:
        st.toast(str(exc), icon=":material/error:")


@st.fragment(run_every=2)
def runs_panel() -> None:
    all_jobs = {}
    states = {}
    labels = {}
    tasks, _ = TASKS.catalogue()
    task_names = {task.id: task.schedule.name for task in tasks}
    for job in Job.recent(HOME):
        try:
            state = job.status(check_worker=False)
        except FileNotFoundError:
            continue
        created = datetime.fromtimestamp(state["created"]).strftime("%b %d %H:%M:%S")
        run_id = job.path.name
        all_jobs[run_id] = job
        states[run_id] = state
        task = state.get("task")
        if task:
            task_names.setdefault(task["id"], task["name"])
        labels[run_id] = f"{created} · {task['name'] if task else state['action']} · {run_id[:7]}"
    if all_jobs:
        with st.popover("Delete logs"):
            st.write("Delete all finished run history and logs across manual and scheduled runs.")
            if st.button("Delete all finished logs"):
                delete_history(list(all_jobs.values()))
    task_id = st.selectbox(
        "Run origin", [None, *task_names], key="activity_origin",
        format_func=lambda value: "Manual runs" if value is None else task_names[value],
    ) if task_names else None
    labels = {
        run_id: label for run_id, label in labels.items()
        if (states[run_id].get("task") or {}).get("id") == task_id
    }
    if not labels:
        st.info("No run history.")
        return
    options = list(labels)
    focus = st.session_state.get("focus_job", options[0])
    selected = st.selectbox("Run history", options, index=options.index(focus) if focus in options else 0,
                            format_func=labels.__getitem__, key=f"history_{focus}")
    job = all_jobs[selected]
    try:
        state = job.status()
        snapshot = job.request()
        raw = job.log_tail("yt-dlp.log")
        log = job.log_tail("workflow.log")
    except FileNotFoundError:
        st.rerun()

    with st.popover("Delete this run", disabled=state["status"] in ACTIVE):
        st.write("Delete this run and its logs from Activity.")
        if st.button("Confirm deletion", key=f"delete_{selected}"):
            delete_history([job])

    st.write(f"**{state['status'].capitalize()}** · {state['phase']}")
    if task := state.get("task"):
        st.caption(f"Scheduled task · {task['name']}")
        if planned := task.get("scheduled_for"):
            display_time = datetime.fromisoformat(planned).astimezone(ZoneInfo(task.get("timezone") or "UTC"))
            st.caption(f"Scheduled for {display_time:%Y-%m-%d %H:%M %Z}")
    if state["status"] in ACTIVE:
        if state.get("row"):
            st.caption(f"Playlist {state['row']} · {state['album']}")
        if job.is_set():
            st.caption("Cancellation requested")
        elif st.button("Cancel run", key=f"cancel_{selected}"):
            job.request_cancel()
            st.session_state.action_notice = (
                f"Stop requested for run {selected[:7]}.", ":material/stop_circle:",
            )
            st.rerun()
    if scan := state.get("scan"):
        (st.error if scan["status"] == "failed" else st.info)(scan["message"])
    batch = dict(snapshot["playlists"])
    can_retry = bool(batch and state["results"] and snapshot["action"] == "run"
                     and Job.active(HOME, task_id=task_id) is None)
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
                if st.button(label, key=f"retry_{row_key}", disabled=not can_retry):
                    try:
                        launch([(row, replace(previous, mode=retry_mode, target=target or ""))],
                               Settings(**snapshot["settings"]),
                               task=TaskRun(task["id"], task["name"]) if task else None)
                        st.rerun()
                    except (OSError, Timeout, ValueError) as exc:
                        st.toast(str(exc), icon=":material/error:")
    if raw:
        if state["status"] in ACTIVE and state["phase"].startswith("Downloading"):
            percentages = re.findall(r"\[download\]\s+([0-9.]+)%", raw)
            if percentages:
                st.progress(min(100, int(float(percentages[-1]))), text="Current download")
        with st.expander("Raw yt-dlp logs"):
            st.code(raw, language=None, wrap_lines=True)
    if log:
        with st.expander("Workflow log"):
            st.code(log, language=None, wrap_lines=True)


def delete_history(jobs: list[Job]) -> None:
    removed = 0
    errors = []
    for job in jobs:
        try:
            removed += job.delete_history()
        except OSError as exc:
            errors.append(f"{job.path.name[:7]} · {exc}")
    if errors:
        details = "\n\n".join(errors)
        st.toast(f"Deleted {removed} run(s). Some logs could not be removed.\n\n{details}", icon=":material/error:")
        return
    if removed:
        st.session_state.action_notice = (f"Deleted {removed} run(s) and their logs.", ":material/check_circle:")
        st.rerun()
    st.toast("No finished runs to delete.", icon=":material/info:")


def diagnostic_panel(settings: Settings) -> None:
    st.subheader("Workflow test")
    source = st.radio("Test audio", ["Sample tracks", "Playlist from saved TOML"], horizontal=True)
    if source == "Sample tracks":
        st.caption("Generates two short audio tracks. No playlist download is needed.")
    else:
        st.caption("Downloads the first two entries of the one playlist selected below. "
                   "If it contains only one track, a sample track fills the second slot.")
    try:
        entries = DOCUMENT.parse(DOCUMENT.text()) if source == "Playlist from saved TOML" else []
    except (OSError, ValueError, tomlkit.exceptions.ParseError) as exc:
        st.error(str(exc))
        entries = []
    selected = None
    if entries:
        selected = st.selectbox(
            "Saved playlist to test", range(len(entries)),
            format_func=lambda index: f"Row {index + 1} · {entries[index].album or entries[index].url}",
        )
    elif source != "Sample tracks":
        st.info("Save a playlist in the Playlists tab to use this option.")

    st.write("Checks tags, create, duplicate skipping, add and replace on a temporary album. "
             "The test also checks normalization when enabled and removes the album afterward.")
    if settings.publish:
        st.info("Publish to Jellyfin is on. The test publishes the temporary album, scans the library, "
                "verifies that its tracks appear, and scans again after cleanup to verify removal.")
    else:
        st.info("Publish to Jellyfin is off. The test uses the local output directory.")
    if st.button("Test workflow", disabled=source != "Sample tracks" and selected is None):
        try:
            if selected is None:
                launch([], settings, "diagnostic")
            else:
                launch([(selected + 1, entries[selected])], settings, "diagnostic-source")
            st.rerun()
        except (ValueError, OSError) as exc:
            st.toast(str(exc), icon=":material/error:")
    st.subheader("Jellyfin scan only")
    st.write("Sends a scan request to the configured Jellyfin server and reports whether it was accepted. "
             "You can use it with publication disabled to retry a scan without downloading or copying files. "
             "Use Test workflow to verify that specific tracks are indexed.")
    if not settings.jellyfin_url:
        st.caption("Set the Jellyfin server URL in Settings to enable this action.")
    if st.button("Request Jellyfin scan", disabled=not settings.jellyfin_url):
        try:
            launch([], settings, "scan")
            st.rerun()
        except (ValueError, OSError) as exc:
            st.toast(str(exc), icon=":material/error:")


def main() -> None:
    st.set_page_config(page_title="Playlist Downloader", layout="wide")
    st.title("Playlist Downloader")
    if notice := st.session_state.pop("action_notice", None):
        st.toast(notice[0], icon=notice[1])
    try:
        settings = read_settings(HOME)
    except (OSError, ValueError, tomlkit.exceptions.ParseError) as exc:
        st.error(f"Settings error: {exc}")
        return
    with st.popover("Download modes"):
        st.markdown(
            "- **Create if absent** skips albums that already exist.\n"
            "- **Add missing tracks** appends new tracks and keeps existing tracks and numbering.\n"
            "- **Replace album** swaps in the complete new album after validation. On a scheduled playlist, "
            "selecting Replace authorizes replacement on every run."
        )
    playlists, scheduled, activity, options, diagnostic = st.tabs(
        ["Playlists", "Scheduled tasks", "Activity", "Settings", "Diagnostics"]
    )
    with playlists:
        playlists_panel()
    with scheduled:
        scheduled_tasks_panel()
    with activity:
        runs_panel()
    with options:
        settings_panel(settings)
    with diagnostic:
        diagnostic_panel(settings)


main()
