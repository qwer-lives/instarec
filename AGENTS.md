# AGENTS.md

`instarec` is a CLI tool and Python library that downloads Instagram livestreams (DASH/MPD), recovering past segments
and recording the live edge concurrently, then muxing everything with `ffmpeg` without re-encoding. See `README.md` for
user-facing usage, CLI arguments and the library API.

## Git

**Never commit** (or push, amend, or otherwise create commits). Leave all changes uncommitted in the working tree; the
maintainer reviews and commits them.

## Development

The project is managed with [uv](https://docs.astral.sh/uv/) (Python >= 3.11). `ffmpeg` must be on `PATH`.
Tools (`ruff`, `pytest`, `instarec`) live inside `.venv` and are not assumed to be on global `PATH` — always invoke them
via `uv run`.

- Setup: `uv sync` creates `.venv/` with the project installed in editable mode and the `dev` group (`pytest`,
  `ruff`).
- Run the local CLI: `uv run instarec <url_or_username> out.mkv` (picks up code changes without reinstalling).
- Tests: `uv run pytest` (note: `tests/test_cli.py` invokes the `instarec` script on `PATH`, so running via `uv run` is
  required). They're plain functions without network access: async code runs through `asyncio.run`, and Instagram is
  replaced by small fakes (a fake `InstagramSession` for the watcher, a fake aiograpi client for the session).
- Lint & format: `uv run ruff check` and `uv run ruff format` (or `uv run ruff format --check`). Run both before
  finishing any change.
- Dependencies: add with `uv add <pkg>` (`--dev` for dev tools) so `uv.lock` stays in sync;
  include the updated `uv.lock` in your changes.
- CI (`.github/workflows/test.yaml`) runs `uv sync --locked`, `uv run instarec --help`, and
  `uv run pytest tests/` on Python 3.11–3.14, plus `ruff check` and `ruff format --check`. Publishing to PyPI
  (`publish.yml`) runs on GitHub releases or manual `workflow_dispatch`: runs tests first, then `uv build` and uploads
  via trusted publishing. The package version lives in `pyproject.toml`.

## Code style

**Follow the existing code style.** Match the surrounding code's naming, structure, comment density (sparse), logging
patterns, and error handling rather than introducing new conventions:

- Formatting and linting are configured in `ruff.toml`: 120-char lines, double quotes, `target-version = "py311"`, and a
  strict rule set (`__init__.py` is excluded). Key rules to keep in mind:
  - `ERA`: **No commented-out code** — delete dead code instead of commenting it out.
  - `PTH`: Use `pathlib.Path` methods (`Path.open()`, `.exists()`, `.unlink()`) instead of `os.path` or builtin `open()`.
  - `ASYNC`: Never use blocking file I/O or `time.sleep` in `async def` functions; use `asyncio.to_thread` (file I/O
    goes through small sync helpers, e.g. `io._append_pair`) or `asyncio.sleep`. The same goes for sync helpers called
    from them, which ruff can't see through: run `ffmpeg` with `utils.run_process`, never `subprocess.run`, so
    concurrent recordings in one event loop don't stall each other.
  - `S` (`flake8-bandit`): `subprocess.run` with dynamic args in `instarec/` requires `# noqa: S603` (`tests/**` ignores
    `S101`, `S607`, `PLW1510`).
  - `TRY301`: Raising and catching an exception inside the same `try` block is flagged; use a helper or restructure.
- Modern type hints (`str | None`, `list[str]`, `dict[str, Any]`) on function signatures.
- Log through the per-task loggers in `instarec/log.py` (`MAIN`, `INIT`, `API`, `MPD`, `PAST`, `SEARCH`, `LIVE_POLL`,
  `LIVE_DL`, `MERGE`, `SUMMARY`, `WATCH`) with f-strings; don't create ad-hoc loggers or use `print` (except in
  `interactive.py`, which talks to the user directly). They log to the `instarec` logger (a `NullHandler` keeps library
  use silent; the CLI configures the root logger) and prefix messages with the recording's `log_context`, which
  `StreamDownloader.run()` sets in the `log.RECORDING` context variable so tasks and threads started inside inherit it.
- Core download modules (`past.py`, `live.py`, `io.py`, `merger.py`) are collections of plain functions
  that take `downloader: "StreamDownloader"` as their first argument, importing `StreamDownloader` only under
  `if TYPE_CHECKING:` to avoid circular imports. Keep that pattern instead of adding methods or classes. Settings come
  from `downloader.options` (`RecordOptions`).
- The public API is what `instarec/__init__.py` exports (`StreamDownloader`, `RecordOptions`, `RecordingError` and its
  subclasses). Keep the README's "Using instarec as a Library" section in sync with it.
- Keep the `README.md` argument tables (shared, `record` only, `watch` only) in sync with `instarec/cli.py` when adding
  or changing CLI options.

## Structure

```
instarec/
  __init__.py       Public API: StreamDownloader, RecordOptions, RecordingError classes
  cli.py            Entry point (`instarec` script -> cli:main_entry): `record` / `watch` subcommands (bare form =
                    record), logging setup, MPD resolution, Ctrl+C handling
  watch.py          `instarec watch`: Targets (name -> user ID, cached), Recordings (one StreamDownloader task per
                    broadcast, dedup, --max-concurrent, output templates, --log-dir), watch()
  options.py        RecordOptions dataclass: recording settings, defaults shared with the CLI arguments
  exceptions.py     RecordingError hierarchy (ManifestError, InitSegmentError) raised when a recording can't start
  downloader.py     StreamDownloader: holds options + shared state, orchestrates the download tasks; run/stop/summary/
                    preview/audio_preview
  mpd.py            Fetch/parse the MPD manifest (xml.etree), select video/audio representations
  past.py           Recover already-broadcast segments (before the first manifest's live edge); follow_segments()
                    downloads a chain of segments for past and live
  live.py           Poll the manifest for new segments and download them (producer/consumer via asyncio.Queue)
  io.py             HTTP fetch with retries/exponential backoff, download + append segment pairs
  merger.py         Concatenate past+live temp files, mux with ffmpeg, clean up segments dir
  interactive.py    Interactive quality selection prompt (-i)
  progress_bar.py   tqdm wrapper styled to match log lines (disabled unless `RecordOptions.progress`)
  proxy.py          normalize_proxy_url() (adds http:// and default ports: aiograpi's push transport needs one),
                    redact_proxy_url() for logs, proxy_connector() (aiohttp; socks5h/socks4a resolve on the proxy)
  utils.py          Async subprocess runner, sidx parser (next_segment_time(), segment_start()), output names
                    (with_container(), segments_dir()), log_segments()
  log.py            Named LoggerAdapters on the `instarec` logger that tag records with a `task_name` and `recording`;
                    FORMAT (the CLI's log line format)
  instagram/        Resolving a username / profile URL / user ID to an MPD URL, and watching for lives over push
    __init__.py     get_client(): CookieClient if --cookies, else CredentialsClient
    client.py       InstagramClient ABC: user_id_of() / fetch_user_id() via lookup.resolve_user, get_mpd()
    lookup.py       resolve_user() -> UserInfo: profile HTML scraping + web_profile_info fallback via curl_cffi
    cookies.py      CookieClient: Netscape cookie file (MozillaCookieJar), web API via curl_cffi
    credentials.py  CONFIG_DIR; load_session(): the InstagramSession of a credentials file, with one
                    session_<username>.json per account in the platformdirs config dir (session_path() takes over the
                    session.json that all accounts shared up to 2.3.0); CredentialsClient: InstagramClient over it
    session.py      Credentials, load_credentials(), InstagramSession: aiograpi login/2FA, session file that keeps
                    the device identity (clear_auth), request() / private_request() with one re-login on
                    LoginRequired
    watcher.py      LiveWatcher: FBNS push listener (reconnect/re-login ladder, one feed/reels_tray/ check for lives
                    already in progress on the first connection unless `check_live_on_start=False`), Broadcast,
                    WatcherState
    _throttle.py    ConnectionLogThrottler: keeps a flapping push connection from flooding the log
    exceptions.py   InstagramError hierarchy (AuthError, UserNotFoundError, UserNotLiveError)
tests/
  test_cli.py       CLI smoke tests (--help, watch --help, --version) run against the installed `instarec` entry point
  test_cli_args.py  parse_args(): implied `record`, starec's argv, watch options, rejected combinations
  test_cli_record.py  `record` end to end: exit status, SIGTERM, missing ffmpeg, Ctrl+C at the prompt
  fake_cdn.py       FakeCDN (a local DASH server whose answers can be overridden), a stub ffmpeg that joins its inputs
  test_recording.py  StreamDownloader against FakeCDN: past + live, gaps, failing requests, stopping, the merge
  test_lookup.py    Identifier normalization and profile HTML parsing
  test_credentials.py  One session file per account, taking over the shared one
  test_session.py   Credentials loading, clear_auth, re-login on LoginRequired
  test_watcher.py   Broadcast parsing, live push handling, the first-connection live check, the recovery ladder
  test_utils.py     next_segment_time() over synthetic sidx boxes
  test_proxy.py     Proxy URL normalization (default ports), redaction, aiohttp connector parsing, aiograpi + SOCKS
  test_past.py      Past recovery's start at publishFrameTime (fake network calls)
  test_io.py        on_preview fires once per preview_wanted with init + segment; a failing callback is contained;
                    a failed write leaves no partial segment
  test_merger.py    A read error of ffmpeg keeps the segments (stub ffmpeg)
  test_mpd.py       Manifests without a segment template, audio or valid timestamps
  test_progress_bar.py  A disabled ProgressBar creates no tqdm (and so no tqdm monitor thread)
  test_watch.py     Output templates, Recordings (dedup, concurrency cap, graceful stop, per-recording logs), Targets
                    (cache, file reload)
```

## Main flows

### 1. CLI startup (`cli.main_entry`)

1. `parse_args`: if the first argument isn't `record`, `watch`, `-h`, `--help` or `--version`, insert `record`, so the
   bare `instarec <url_or_username> <output_path>` keeps working. Both subparsers share two parent parsers
   (`_common_options`: credentials and logging; `_recording_options`: everything that becomes `RecordOptions`);
   `--cookies` and `-i` exist only on `record`. Invalid combinations (`watch` without targets or with targets and
   `--any`, a bad `--output` template, `--max-concurrent` < 1) are `parser.error`s.
2. Configure logging (`TqdmStreamHandler` so logs don't break progress bars; `TaskNameFilter` defaults `task_name` to
   `SYSTEM`; `log.FORMAT`; suppresses noisy `aiograpi` / `httpx` / `*_request` loggers unless `-v`). For `record`,
   default the output extension to `.mkv` if omitted.
3. `asyncio.run(main(args))` (`record`) or `asyncio.run(watch_main(args))` runs the rest in one event loop and exits with
   its status (1 on any error, a failed merge included; 130 when interrupted):
   - `resolve_mpd_url`: if the input contains both `live-dash` and `.mpd`, use it directly as the MPD URL; otherwise
     `async with instagram.get_client(...) as client`: `client.get_mpd(identifier)`. Instagram errors (including
     `UserNotLiveError`) are logged.
   - With `-i` / `--interactive`, `interactive_stream_selection` fetches the manifest and prompts for representation
     IDs, which override `--video-quality` / `--audio-quality`.
   - `record`: builds `RecordOptions` from the args (`record_options`), creates the `StreamDownloader`, installs
     `stop_on_interrupt(stop, …)` (the first SIGINT, SIGTERM or, on Windows, SIGBREAK, calls `stop`; the second cancels
     the task, aborting the merge), awaits `run()` and logs the recorded segments per track (`utils.log_segments`).

### 2. MPD resolution (`instagram.InstagramClient.get_mpd`)

Normalize the identifier (strip profile URL, `@`) → resolve a numeric user ID if needed (`fetch_user_id`) → query
`live/web_info` for `dash_abr_playback_url` → if not live, check the user's story feed `broadcast` (covers co-hosts) →
otherwise raise `UserNotLiveError`.

- **User ID resolution (`InstagramClient.fetch_user_id` → `lookup.resolve_user`)**: shared by both clients via
  `curl_cffi` (`AsyncSession(impersonate="chrome")`). Scrapes `https://www.instagram.com/{username}/` HTML for Relay JSON
  (`xig_user_by_username`) or regex ID patterns, falling back to `i.instagram.com/api/v1/users/web_profile_info/`.
- **`CookieClient` (`--cookies`)**: loads a Netscape cookie file (`MozillaCookieJar`), sets `x-csrftoken` from the
  `csrftoken` cookie, and queries the web live/story endpoints via `curl_cffi`.
- **`CredentialsClient` (default)**: reads `username`, `password`, and optional `totp_seed` (`totp` / `2fa_seed`) from
  `--credentials` or `<user_config_dir>/instarec/credentials.json` and builds an `InstagramSession` cached in
  `<user_config_dir>/instarec/session_<username>.json` (preserving device UUIDs across re-logins). The session logs in
  with aiograpi, retries once with a full re-login on `LoginRequired`, and exposes its cookies via `get_cookies()` so
  `InstagramClient.fetch_user_id` can use them with `curl_cffi`.

### 3. Watch (`instarec watch`: `cli.watch_main` → `watch.watch`)

1. Load `credentials.json` (warn without `totp_seed`). Unless `--any`, `watch.Targets` resolves the targets (command
   line + `--targets-file`): numeric IDs as they are, usernames from `<user_config_dir>/instarec/user_ids.json` or
   `lookup.resolve_user` (web, one lookup per new name, cached).
2. `watch.Recordings` gets `RecordOptions` with `progress=False`, the `--output` template, `--max-concurrent` (a
   semaphore) and `--log-dir`.
3. `watch.watch` runs `LiveWatcher(session, recordings.on_live, accept_user=targets.accepts, …)` until the first Ctrl+C
   sets the stop event (or the listener ends by itself), plus `Targets.keep_updated` (reloads the targets file when it
   changes, retries failed lookups). Once the push connection is first up, `LiveWatcher` also hands over the targets
   already live (`_check_live_now`: one `feed/reels_tray/` request, `broadcasts` entries, not repeated on reconnects),
   unless `--no-live-check`. `Recordings.on_live` ignores broadcast IDs it has seen and starts each new broadcast as its
   own task (not the watcher's, so stopping the watcher doesn't cancel it): set `log.RECORDING` to the username, fill
   the template (`output_path`, file-name-safe values), wait for a slot, claim an unused output name (`_claim_output`),
   add a per-recording `FileHandler` filtered on the `recording` attribute (`log.add_recording_handler`),
   `StreamDownloader.run()`, log the segments line. A recording that can't start is retried (`START_RETRY_DELAYS`).
4. After the watcher stops, `Recordings.stop()` stops every recording gracefully and `wait()` waits for every merge; a
   second Ctrl+C cancels the main task, which cancels the recordings (aborting their merges).

### 4. Download (`StreamDownloader.run`)

All download state lives on the `StreamDownloader` instance (`options`, `session`, `stream_info`,
`live_download_queue`, `stop_event`, `segment_results`, `bytes_written`,
`video_init` / `latest_video` for `preview()`), and the task modules read/mutate it. HTTP requests during downloading
use `io.client_session()` (with `proxy.proxy_connector()` when `--proxy` is set; never log a proxy URL without
`redact_proxy_url()`). `stop()` sets `stop_event` through `call_soon_threadsafe`, so it works from any thread, and drops
the downloads that are still running after `STOP_GRACE_SECONDS`.

1. Create `<output_stem>_segments/` next to the output file, deleting the `.tmp` files of an earlier recording.
2. `_fetch_initial_mpd`: parse the manifest, pick video/audio representations (preferred IDs in order, else highest
   bandwidth), and record `initial_t` (last segment timestamp = boundary between past and live) and
   `publish_frame_time`. Raises `ManifestError` if the manifest can't be fetched or parsed.
3. `_download_init_segments`: download the video/audio fMP4 initialization segments (`ftyp`+`moov`) into
   `video_past.tmp` / `audio_past.tmp` (always written to `*_past.tmp`, even when `--no-past` is set, so concatenating
   `*_past.tmp` + `*_live.tmp` always starts with the init header). Raises `InitSegmentError` if either fails. The
   video init is kept in memory for `preview()`, which appends the latest live (else past) video segment. While
   `preview_wanted` is set, the next video segment written (`io.download_and_append_segment`) clears it and calls the
   optional `on_preview(preview())` callback once (exceptions logged).
4. Run concurrently in an `asyncio.TaskGroup`, so an error in one ends the others before the merge:
   - `live.poll_live_manifest`: every `--poll-interval` (waiting on `stop_event`), fetch the MPD (one attempt) and queue
     the segment timestamps after the last queued one (`initial_t` right away). The manifest lists only the last ~4 s, so
     one without the last queued segment marks its first new timestamp as `after_gap`. Once the live has ended it lists
     ~10 s, also segments already recovered after a gap: never queue older ones. Always processes remaining segments in
     the manifest before stopping (pushing `None`) on the `x-fb-video-broadcast-ended` header or after
     `--live-end-timeout` seconds without new segments. On `stop()` it pushes `None` right away.
   - `live.process_live_downloads`: consume the queue, appending media segments (`moof`+`mdat`) to `video_live.tmp` /
     `audio_live.tmp`. A 404 is retried twice (`io.LIVE_NOT_FOUND_RETRIES`), unlike in the past, where it usually means
     a gap. Before a timestamp `after_gap`, `past.follow_segments` recovers the segments since the last one
     (they stay on the CDN) and counts those it can't get as missing. Pauses of the live don't cause a search: the
     manifests around them overlap.
   - `past.download_past_segments` (unless `--no-past`): start at `publishFrameTime` (or forward search from 0), append
     each segment to `*_past.tmp`, and get the next timestamp from the video segment's `sidx` box
     (`utils.next_segment_time`: earliest presentation time + duration; segments are named by presentation time, which
     `tfdt` doesn't match on renditions with reordered frames). On a missing segment or no `sidx`, it
     tries the last segment's duration, and then `search_forwards_for_next_segment` fires concurrent
     `HEAD` requests (bounded by `--max-search-requests`) in batches of `--search-chunk-size` up to
     `--end-stream-miss-threshold` or the live edge. Both loops check `stop_event` between segments / batches.
5. `finally` (also runs on `stop()`, cancellation or errors): `merger.finalize_video` muxes video and audio with
   `ffmpeg -c copy`, each read as `concat:<*_past.tmp>|<*_live.tmp>` (no intermediate copy) and the
   video delayed by the audio's lead (`-itsoffset`), through
   `utils.run_process` (adding `-movflags +faststart` for `.mp4`; cancelling kills ffmpeg), and removes the `.tmp` files
   unless `--keep-segments` or ffmpeg reported a read error (it still exits with 0 then: `merger.READ_ERROR`). `run()`
   then returns `summary()`.

Segment URLs are built by substituting `$Time$` in the representation's `SegmentTemplate@media` and joining onto the
MPD's base URL. A segment pair counts as successful only if both video and audio download. When writing one fails,
`io._append_pair` shortens the file back: ffmpeg loses everything after a partial segment, the live file included.
