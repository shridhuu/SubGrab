# SubGrab

Created by **[Shridhuu](https://github.com/shridhuu)** · [Join Shridhuu’s Crib on Discord](https://discord.gg/nZwpEP78SG)

[![Checks](https://github.com/shridhuu/SubGrab/actions/workflows/checks.yml/badge.svg)](https://github.com/shridhuu/SubGrab/actions/workflows/checks.yml)
[![License GPLv3](https://img.shields.io/badge/license-GPLv3-blue)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)

Download subtitle tracks by episode and language, convert local subtitles, and collect the fonts used by ASS styles. The terminal app, desktop queue, converters and offline tests all live in **[SubGrab.py](SubGrab.py)**.

## Windows download

**[Download SubGrab 1.0.1 for Windows x64](https://github.com/shridhuu/SubGrab/releases/download/v1.0.1/SubGrab-1.0.1-windows-x64.zip)** · [Checksums and release notes](https://github.com/shridhuu/SubGrab/releases/latest)

Extract the ZIP. Double-click `SubGrab.exe` for guided prompts or run `.\SubGrab.exe --gui` in PowerShell for the desktop queue. The executable is unsigned and includes the Python runtime. Matching source and third-party notices are in the archive.

**Upgrading from 1.0.0** — Open the new EXE. If the old one reported a missing browser in a temporary `_MEI` folder, the new version will reuse a matching Chromium installation in your Playwright cache. Guided mode offers to install Chromium if needed. For desktop or unattended use, run `.\SubGrab.exe --install-browser` once if Chromium is missing. Check startup anytime with `.\SubGrab.exe --check-browser`.

### Download your first episode

1. Paste a Youku, WeTV or Bilibili.tv play URL and press Enter.
2. Check the language list. Enter a code such as `en`, several codes such as `en,chs`, or `all`. Press Enter for English.
3. Enter an episode number such as `1`, a range such as `1-5`, or a list such as `1-5,8`. Press Enter for every available episode.
4. Review the episode count and languages, then press Enter to confirm or type `n` to cancel.

## Run from source

Use Python 3.11 or newer. In Windows PowerShell, run these commands from the directory where you want to keep SubGrab.

```powershell
git clone https://github.com/shridhuu/SubGrab.git
cd SubGrab
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python SubGrab.py --gui
```

On Linux or macOS, create the environment with `python3 -m venv .venv`, activate it with `source .venv/bin/activate`, then run `python -m pip install -r requirements.txt`. The desktop interface requires Tkinter. The terminal works without it.

The examples below use `python` from the activated environment. In PowerShell you can substitute `.\.venv\Scripts\python` throughout.

**For Youku and WeTV**, install the Chromium headless shell once with `python SubGrab.py --install-browser`. On Linux, install any required OS libraries with `python -m playwright install --with-deps chromium` if needed.

| Input | How it works |
| --- | --- |
| Youku play page | Reads the episode list, checks rendered tabs when needed and captures subtitle manifests in Chromium |
| WeTV or iflix play page | Reads episode metadata and pagination, then captures subtitle tracks in Chromium |
| Bilibili.tv or biliintl.com | Uses HTTP for discovery and track selection |
| Local file or direct HTTP(S) URL | Reads ASS, SRT, WebVTT or Bilibili-style JSON |
| Direct subtitle playlist URL | Merges unencrypted WebVTT media segments from an M3U8 playlist |
| YouTube or other supported video pages | Optional public captions through yt-dlp. Install with `python -m pip install yt-dlp`. Use `--external` for other sites. Support varies by extractor. |

Use only sources you have permission to access and save. Site availability, region, account requirements and page changes can affect results. SubGrab has no login or DRM decryption feature. Subtitle and font rights remain with their owners.

## Start a download

Run `python SubGrab.py` for guided prompts or `python SubGrab.py --gui` for a desktop queue. Paste one link per line or select local files. **Languages** checks the selected episodes. **New only** refreshes discovery and skips verified outputs. **History** lists recent runs.

For scripts, replace the quoted placeholders with actual sources. A URL alone selects English and all discovered episodes without prompting.

```powershell
python SubGrab.py "PLAY_URL" --list-tracks -e 1-5
python SubGrab.py "PLAY_URL" -e 1-12,15 -l en,chs --no-mt --format both
python SubGrab.py "PLAY_URL" -l all --new-only -o "D:\Subtitles"
python SubGrab.py "PLAY_URL" --name "{title} - S{season:02}E{episode:02}.{lang}" --season 2
```

Common codes include `en`, `chs`, `cht`, `ja`, `kr`, `id`, `th` and `vi`. Use `default` for the provider's default track or `all` for one track per language. Where a provider identifies automated captions, human tracks take precedence. `--no-mt` excludes marked machine translations even when no alternatives remain.

By default, output goes under a folder named after the series.

```text
Example Series/
├── EP01.en.ass
├── EP01.en.srt
├── EP01.chs.ass
├── EP01.chs.srt
└── Fonts/
```

Use `--legacy-names` with one language to omit the suffix. Custom templates support `{title}`, `{season}`, `{episode}`, `{lang}`, `{id}` and `{platform}`. Include the episode or video ID. The extension is automatic.

## Convert and check files

```powershell
python SubGrab.py "dialogue.ass" -l ja --format both --no-fonts
python SubGrab.py "captions.vtt" --delay -0.45 --clean --remove-duplicates --validate
python SubGrab.py "episode.srt" --encoding utf-8-sig --report check.json
python SubGrab.py --fonts-only "D:\Subtitles\Example Series"
```

For a direct file or link, the first language code labels its single track. SubGrab does not translate text. Positive delays move subtitles later. Negative delays clip cues at zero and discard cues ending before zero.

| Format | Saved files |
| --- | --- |
| `auto` | Keep ASS and SRT, convert VTT and JSON to SRT |
| `original` | Keep ASS, VTT or SRT. JSON becomes SRT and playlists become merged text |
| `both` | Original format plus SRT when distinct |
| `srt` or `--srt` | SRT only |
| `ass` or `vtt` | Require that source format |

Every saved subtitle is checked for dialogue and valid time ranges. `--validate` also reports cue count, repeated cues, adjacent overlaps, last end time and replacement characters. Overlaps can be intentional. SRT cannot preserve complex ASS drawings, positions, styling or karaoke. Keep the original when appearance matters.

Font collection scans ASS files in the series folder, checks local and cached font metadata, and can search known font packages and Google Fonts. It reports available license metadata and characters absent from the combined font collection. Coverage is advisory and does not guarantee rendering with a particular style. Use `--no-fonts` to disable scanning and network lookups. Check font licenses before sharing files.

## Batch, recovery and history

Save one URL or local path per line in a UTF-8 file. Lines beginning with `#` are ignored. Relative paths resolve from the working directory.

```powershell
python SubGrab.py --batch urls.txt --report run-01.json --log
python SubGrab.py --history
python SubGrab.py --retry-failed
python SubGrab.py --retry-failed 7
```

- Repeating a command skips outputs whose recorded episode, language, processing settings and content hash still match. Untracked or edited files are protected. Use a different output directory or explicitly choose `--overwrite` to replace them.
- Resume works at the completed file level. Interrupted network transfers restart. A missing language produces a partial result when another language succeeded.
- A retry uses the saved options for the selected run. Supply the source again for failures before discovery or direct URLs containing query parameters. Choose a fresh filename for each JSON report.
- On a Windows terminal, press **P** to pause or resume the queue, **S** to skip an active job, **R** to queue a retry pass, **L** for recent statuses, or **Q** to stop. A pause lets active transfers finish.
- Exit codes are `0` for success or a declined prompt, `1` for setup errors, `2` for incomplete results or invalid arguments, and `130` for interruption.

## Preferences and privacy

`python SubGrab.py --init-config` creates a starter file at `~/.subgrab/config.toml`. Use `--config PATH` for another file. Command-line settings take precedence. Run `python SubGrab.py --help` to see all flags.

```toml
lang = "en,chs"
format = "both"
no_mt = true
workers = 6
browser_workers = 4
font_workers = 4
http_workers = 16
segment_workers = 6
retries = 3
timeout = 12
page_timeout = 24
cache_minutes = 10
```

The state directory holds SQLite history, source identifiers and paths, output hashes, cached episode and language listings, font metadata, downloaded fonts and optional logs. Set `SUBGRAB_HOME` to move it. Use `--cache-minutes 0` to bypass discovery caching. Do not publish your state directory, signed links, reports or private subtitles. Optional `GITHUB_TOKEN` is used for GitHub font metadata requests.

## Development

```powershell
python SubGrab.py --self-test
python -m pip install pyinstaller
python -m PyInstaller --onefile --console --name SubGrab SubGrab.py
.\dist\SubGrab.exe --self-test
.\dist\SubGrab.exe --install-browser
.\dist\SubGrab.exe --gui
```

The offline suite uses synthetic subtitles and mocked HTTP responses. It does not verify live provider availability. Chromium is installed separately. To contribute, include a small, anonymized regression case in `self_test()` and keep the application in a single script.

See the [changelog](CHANGELOG.md) for release notes and the [contribution guide](CONTRIBUTING.md) for bug reports.

## License

Copyright © 2026 shridhuu. SubGrab is distributed under the [GNU General Public License, version 3 only](LICENSE). This license covers SubGrab's code. Third-party dependencies, fonts and subtitles have their own terms.
