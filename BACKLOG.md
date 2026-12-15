# Backlog

## Streamlit migration and Jellyfin publishing

The maintainer has agreed on the workflow below. Implementation is pending a separate request.

### Launch, interface, and release

- Replace PyQt6 with Streamlit. On the maintainer's Windows PC, `python main.py` should start the local web interface and open it in a browser.
- Keep a CLI for interactive and unattended use. Streamlit and the CLI share the Python processing engine, settings, publication rules, and run results. The engine, repository layout, CLI syntax, and configuration format may change freely for v2. Compatibility with the previous implementation is optional.
- Use standard Streamlit components and simple light and dark themes. Refine the layout and information shown after hands-on use.
- Release the completed new application as `v2.0.0`, then follow Semantic Versioning. Keep the package version aligned with the release tag when publishing.
- Defer Docker packaging, home lab deployment, and container distribution until the maintainer is ready to revisit deployment. Native local operation and Jellyfin publishing are part of v2.

### Playlist editing and execution

- Accept pasted YouTube and SoundCloud playlist links or an imported TOML file. Show both in the same editable table. Each row has its own album metadata and publication mode.
- Use `playlists.toml` as the saved source for the table and file-based CLI runs. Refresh the table within a few seconds of a valid external edit. Keep the last valid view and show the parsing error while an external edit is invalid.
- Provide **Save** for table edits and preserve TOML comments. When the file changes while table edits are pending, keep the draft and surface the conflict before writing. **Start** validates and saves the table, then runs the batch from a snapshot of those settings.
- Let the CLI run the shared TOML file or accept a one-off import. A one-off import has a run result without adding a row to the saved table. Use the same readable messages for people and automation.
- Show progress, allow cancellation, and report each playlist by row number and album name. Include added and skipped tracks, conflicts, and failures. Let users rerun a selected row. Continue independent playlists when one fails, and make progress and results available when the page reconnects.

### Albums and audio

- Publish one album per folder. Every track in that folder has the same album tag. Track artists may vary, whether the album is an artist release, a soundtrack, or a compilation.
- Support editable album metadata including album title, year, genre, and cover. Use source track titles and artists when available. Allow an optional album artist independently of the track artist.
- Keep MP3 for the first version. **Normalize audio** is optional and applies only to newly downloaded tracks. Use FFmpeg loudness normalization and verify measured loudness, peak levels, tags, and artwork on the final files. Use the current −15 LUFS target as a starting point for validation.
- Treat normalization of the existing music library as separate work.

### Destinations and publication modes

- **Publish to Jellyfin** is a persistent setting shared by the interface and CLI, disabled by default. When disabled, the batch writes finished albums to the local output directory. When enabled, it prepares them locally, publishes to the configured music mount, and requests a Jellyfin scan after successful copies. The setting applies to subsequent batches.
- Resolve album destinations from the filesystem. Use the app's recorded album location for previous imports and inspect album tags for candidates already in the configured destination. Use album artist or year to distinguish candidates when available. If multiple matches remain, show their metadata so the user can choose without entering a path. The CLI reports ambiguous candidates and requires an explicit selection.
- Track previous imports by source platform and track ID within each destination album. Use title, artist, and duration to identify possible matches in older files. Report ambiguous matches for review.

| Mode | Expected behavior |
| --- | --- |
| Create if absent (default) | Check the destination before downloading. If the album already exists, report the playlist row, album name, and reason it was skipped. The user can retry that row in another mode. |
| Add missing tracks | Keep existing tracks and track numbers. Append new tracks in source order. Removing tracks from a source playlist never removes them from the album. |
| Replace album | Require an explicit choice for that album and run. Prepare and verify the full new album before replacing the old one. An empty or incomplete download leaves the existing album in place. Keep a recoverable copy outside the scanned library during the replacement. |

- Keep preparation files out of the scanned music library. Coordinate writes to the same album across the web interface and CLI. If copying succeeds and the scan fails, allow a scan-only retry. Report scan status separately from publication status.

### Implementation order and acceptance checks

1. **Local workflow.** Launch from `python main.py` on Windows with publication disabled. Verify pasted links and TOML import, both directions of file synchronization, invalid and concurrent edits, cancellation, and one download per source with tags and cover. Check normalized audio on representative tracks.
2. **Publication modes.** Run the same OST twice in default mode and verify the second run skips it before downloading. Import a second SoundCloud selection after clearing the source playlist and verify the old tracks stay in place without duplicates. Verify interrupted replacement preserves the previous album.
3. **Jellyfin integration from the native app.** Run a batch from Streamlit and a one-off import from the CLI against a test destination. Confirm that Jellyfin indexes each album with the expected titles, artists, order, and artwork, and that tracks play in a client. Verify a scan-only retry after a scan failure.

### Proposed workflow diagnostic

- Expose the same **Test workflow** action in Streamlit and the CLI. Use short, repeatable test tracks for the default run. Optionally select entries from the current TOML to exercise real source extraction.
- Run the normal pipeline against a dedicated temporary album and test destination. Report preparation, metadata, optional normalization, publication, scan requests, indexing, and cleanup separately. In local mode, verify the finished files directly. With Jellyfin enabled, verify that the expected tracks appear after the scan.
- Exercise the three publication modes with controlled inputs. Create a test album, confirm a repeated create is skipped, add a new track, then replace the album with a known track list.
- Track the files created by the run, clean up only those artifacts, and request a final Jellyfin scan after cleanup. Report any remaining files or indexed entries.

### Open implementation decisions

- Confirm how tracks without source artist metadata should be labeled. Validate the normalization target and peak limit on representative music before finalizing defaults.
- Decide which progress details to show during a download. Start with a proposed combination of a concise progress view and expandable raw yt-dlp logs.
- Confirm how much of the proposed workflow diagnostic to expose in the first release. Keep tests repeatable and report the stage that failed.
