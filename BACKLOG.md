# Backlog

## v2.0.0 release preparation

- Evaluate the default normalization target and peak limits on representative music.
- When the release is approved, align the package version with the `v2.0.0` tag and publish the release.

## Scheduled playlist imports

Idea for a future release. Add a dedicated panel to configure recurring playlist imports in the application. Give each task its own TOML file for playlist inputs and import settings. Let the user choose a daily or weekly schedule and the time of day.

For example, run a SoundCloud playlist every day at 22:00 in **Add missing tracks** mode. Import tracks from the current playlist that are missing from the destination album and keep the tracks already present.

Reuse the existing import workflow. The scheduling mechanism and the presentation of scheduled runs and their logs remain open. Consider a shared **Activity** history and a history scoped to each task when designing the feature.

## Deferred deployment

- Revisit Docker packaging, home lab deployment, and container distribution when the maintainer is ready.
