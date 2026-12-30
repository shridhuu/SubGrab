# Changelog

## 2.0.0

First public release of the single-script application.

### Added

- Desktop queue, episode language matrix, batch input and JSON reports
- Local subtitle conversion, direct HTTP(S) downloads and optional yt-dlp captions
- SQLite history, output verification, retry by run ID and new-episode checks
- TOML preferences, custom filenames and separate resource limits
- Cue timing shifts, whitespace cleanup, duplicate removal and validation reports
- Cached font metadata, weight and italic selection, coverage hints and license metadata
- Built-in offline regression tests and GitHub Actions checks

### Changed

- The default filename now includes a language code. Use `--legacy-names` for a single language without a suffix.
- `--srt` produces SRT. Use `--format both` to keep an original ASS or VTT file too.
- A URL supplied without language options defaults to English. Interactive prompts are available by launching with no source.
- Only outputs verified against local history are eligible for automatic reuse. Earlier files without a matching record require a separate destination or explicit overwrite.
- Missing episodes, missing requested languages and font collection failures produce a nonzero exit code.

### Fixed

- Machine-only tracks no longer defeat `--no-mt`.
- Unverified play links are no longer automatically assigned episode 1.
- UTF-16 ASS input, malformed timestamps and header-only files receive consistent handling.
- Segmented WebVTT timelines use timestamp maps and remove exact repeated cues.
