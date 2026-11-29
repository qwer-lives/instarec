# instarec: Instagram Livestream Downloader

`instarec` is a Python-based command-line tool for downloading Instagram livestreams. It is designed to be robust, featuring concurrent downloading of video and audio segments, recovery of past segments, and automatic merging of the final video file.

## Features

-   **Interactive Quality Selection**: Interactively choose from available video and audio stream qualities.
-   **Past and Live Recording**: Downloads both previously broadcasted segments and continues to record the livestream in real-time.
-   **Optimized Performance**: Downloads segments efficiently and merges the final video without needing to re-encode.
-   **Segment Loss Detection**: Reports how many segments were recorded and which are missing.
-   **Flexible Usage**: Use either a direct `.mpd` manifest URL or an Instagram username to start a download.
-   **Watch Mode**: Record every live of chosen accounts as it starts, from Instagram's push notifications instead of polling.
-   **Customizable**: Offers a wide range of command-line arguments to tailor the downloading process.
-   **Python API**: Record livestreams from your own code with `StreamDownloader`.

## Installation

### Prerequisites

You must have **`ffmpeg`** installed and accessible in your system's PATH. It is required for merging the final video and audio files.

### Standard Installation

The recommended way to install `instarec` is via pip:

```bash
pip install instarec
```

This will install the tool and make the `instarec` command available in your terminal.

## Usage

`instarec` has two commands:

-   **`instarec record`** (the default, so `record` can be left out) records one live now, from a direct `.mpd` URL, an Instagram profile link, a username or a user ID.
-   **`instarec watch`** listens for Instagram's live push notifications and records every live of the accounts you choose as it starts. See [Watching for Lives](#watching-for-lives).

### Basic Examples

-   **Download from an MPD URL with interactive quality selection and mux to MKV:**
    ```bash
    instarec <mpd_url> my_video.mkv -i
    ```

-   **Download from an MPD URL with the best available quality and mux to MP4:**
    ```bash
    instarec <mpd_url> my_video.mp4
    ```

-   **Download with specific video/audio quality:**
    ```bash
    instarec <mpd_url> my_video.mkv --video-quality <video_id>
    ```

-   **Record a user's current live** (needs [cookies or credentials](#using-instagram-usernames-requires-authentication)):
    ```bash
    instarec <username> my_video.mkv
    ```

    A user whose name is `watch` or `record` is recorded with an explicit command: `instarec record watch my_video.mkv`. To record a user's lives as they start, use [`instarec watch`](#watching-for-lives).

### Manually Getting the MPD URL

You can manually find the manifest URL (`.mpd`) thourgh the browser:

1.  Open the Instagram livestream in a web browser.
2.  Open the **Developer Tools** (usually by pressing `F12` or `Ctrl+Shift+I`).
3.  Go to the **Network** tab.
4.  In the filter box, type `.mpd` to find the manifest request.
5.  Right-click the request and copy the full URL.

### Using Instagram Usernames (Requires Authentication)

To download by specifying a username, profile link, or user ID, you must authenticate with Instagram. Two authentication methods are supported: **Cookie-based** and **Credentials-based**.

> [!WARNING]
> Instagram is known for flagging accounts that make automated requests. Continuously polling a user's live status **may get your account flagged or temporarily blocked**. Use this feature at your own risk.

#### 1. Cookie-Based Authentication

This method uses session cookies exported from your browser.

1.  **Export your Instagram cookies:**

    Log into Instagram in your browser, then export your cookies in **Netscape** format as a `.txt` file using a browser extension such as [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc).

2.  **Pass the cookie file with `--cookies`:**
    ```bash
    instarec <username> my_video.mkv --cookies cookies.txt
    ```

#### 2. Credentials-Based Authentication

This method logs in with your username and password through [aiograpi](https://github.com/subzeroid/aiograpi).

1.  **Configure Credentials:**

    Create a `credentials.json` file in the default configuration directory:
    *   **Linux**: `~/.config/instarec/credentials.json`
    *   **macOS**: `~/Library/Application Support/instarec/credentials.json`
    *   **Windows**: `%LOCALAPPDATA%\instarec\instarec\credentials.json` (or `C:\Users\<YourUser>\AppData\Local\instarec\instarec\credentials.json`)

    Alternatively, you can place `credentials.json` anywhere and pass its path using `--credentials /path/to/credentials.json`.

    The content of `credentials.json` supports an optional `totp_seed` for two-factor authentication (2FA):
    ```json
    {
      "username": "your_instagram_username",
      "password": "your_instagram_password",
      "totp_seed": "JBSWY3DPEHPK3PXP"
    }
    ```

    * **`totp_seed`** *(optional)*: Your 2FA TOTP seed from Instagram. If omitted or empty, standard password-only login will be attempted.

    > **Note**: A cached `session.json` is automatically saved in the same directory after the first successful login, avoiding repeated logins on subsequent runs.

### Watching for Lives

`instarec watch` keeps a push notification connection to Instagram (FBNS, the same channel the Android app uses) and starts a recording as soon as a target goes live. It doesn't poll: when it starts, one request finds the targets that are already live, and after that Instagram is only queried when a push says someone went live.

```bash
# record these accounts whenever they go live
instarec watch alice bob 1234567890 -o "lives/{username}/{date:%Y%m%d_%H%M%S}_{broadcast_id}.mkv"

# targets from a file (one per line, # comments), re-read when it changes
instarec watch --targets-file targets.txt --max-concurrent 3 --log-dir logs

# every live this account gets a notification for
instarec watch --any --no-past
```

Requirements:

-   [Credentials-based authentication](#2-credentials-based-authentication): push notifications need a mobile login, so `--cookies` can't be used. Add `totp_seed` if the account has two-factor authentication, or logging in again after the session expires fails.
-   The account must **follow** every target, with live notifications enabled: on the target's profile, tap the bell and set *Live videos* to *All*, and don't turn off *Live videos* in the account's notification settings. Lives that start while `instarec watch` is disconnected (between a drop and the reconnect) are missed.
-   Run one `instarec watch` per account at a time: two push connections sharing `session.json` disconnect each other.

Each broadcast is recorded once, even if its push arrives twice, and its log lines are prefixed with the username. Usernames are resolved to user IDs once and cached in `user_ids.json` next to `credentials.json`. The output template takes `{username}`, `{user_id}`, `{full_name}`, `{broadcast_id}`, `{title}` and `{date:%…}` (when the live started); values are made safe for file names, and `.mkv` is added if the template has no extension.

### Command-Line Arguments

Options shared by `record` and `watch`:

| Argument                 | Short | Description                                                                                   |
| ------------------------ | ----- | --------------------------------------------------------------------------------------------- |
| `--credentials`          |       | Path to a custom `credentials.json` file (overrides default config path).                    |
| `--log-file`             |       | Path to a file to write logs to.                                                              |
| `--verbose`              | `-v`  | Enable verbose (`DEBUG` level) logging.                                                       |
| `--quiet`                | `-q`  | Suppress informational (`INFO` level) logging.                                                |
| `--video-quality`        |       | One or more representation IDs for video, in order of preference.                             |
| `--audio-quality`        |       | One or more representation IDs for audio, in order of preference.                             |
| `--poll-interval`        |       | Seconds to wait between polling the manifest for live segments.                               |
| `--max-search-requests`  |       | Maximum concurrent requests when searching for past segments.                                 |
| `--download-retries`     |       | Number of retries for a failed segment download.                                              |
| `--download-retry-delay` |       | Initial delay in seconds between download retries.                                            |
| `--check-url-retries`    |       | Number of retries for a failed URL check.                                                     |
| `--proxy`                |       | Proxy URL (e.g. `http://user:pass@host:port`, `socks5://host:port` or `socks5h://host`; `h` resolves names on the proxy, SOCKS defaults to port 1080). |
| `--no-past`              |       | Do not download past segments, start with the livestream.                                     |
| `--end-stream-miss-threshold` |  | Number of consecutive timestamps to search before assuming the past stream has ended.         |
| `--search-chunk-size`    |       | Number of segments to check for existence in a single batch when searching.                   |
| `--live-end-timeout`     |       | Seconds to wait without a new live segment before assuming the stream has ended.              |
| `--past-segment-delay`   |       | Minimum time in seconds between each past segment download.                                   |
| `--keep-segments`        |       | Do not delete the temporary segments directory after finishing.                               |
| `--ffmpeg-path`          |       | Path to the `ffmpeg` executable.                                                              |

`record` only:

| Argument                 | Short | Description                                                                                   |
| ------------------------ | ----- | --------------------------------------------------------------------------------------------- |
| `url_or_username`        |       | The URL of the `.mpd` manifest, a profile URL, an Instagram username, or a raw user ID.      |
| `output_path`            |       | Destination filepath for the final video. Defaults to `.mkv` if no extension is provided.     |
| `--cookies`              |       | Path to a Netscape-format cookie file for Instagram authentication.                           |
| `--interactive`          | `-i`  | Interactively select video and audio quality.                                                 |

`watch` only:

| Argument                 | Short | Description                                                                                   |
| ------------------------ | ----- | --------------------------------------------------------------------------------------------- |
| `TARGET ...`             |       | Usernames, profile URLs or user IDs to record.                                                |
| `--any`                  |       | Record every live the account gets a notification for, instead of targets.                   |
| `--targets-file`         |       | A file with one target per line (`#` comments), reloaded when it changes.                     |
| `--output`               | `-o`  | Output path template (default: `{username}/{date:%Y%m%d_%H%M%S}_{username}_{broadcast_id}.mkv`). |
| `--max-concurrent`       |       | Maximum simultaneous recordings; a live that has to wait starts late, and past recovery fills in its start. |
| `--log-dir`              |       | Also write a log file per recording to this directory.                                        |

### Stopping a Recording

Press `Ctrl+C` (or `Ctrl+Break` on Windows) to stop a recording early: `instarec` stops downloading and merges what it has recorded into the output file. Press it again to abort without merging; the downloaded segments are kept in the `<output>_segments` directory. In `instarec watch`, the first `Ctrl+C` stops watching and stops and merges every running recording.

## Using instarec as a Library

`StreamDownloader` records a livestream from its `.mpd` URL the same way the command line does, and `RecordOptions` holds the same settings as the command-line arguments, with the same defaults.

```python
import asyncio

from instarec import RecordOptions, StreamDownloader


async def main():
    downloader = StreamDownloader(mpd_url, "my_video.mkv", RecordOptions(no_past=True), log_context="my_stream")
    recording = asyncio.create_task(downloader.run())
    await asyncio.sleep(60)
    downloader.stop()
    summary = await recording


asyncio.run(main())
```

-   **`run()`** records until the livestream ends or `stop()` is called, merges the output file and returns `summary()`. It raises `ManifestError` or `InitSegmentError` (both `RecordingError`) when the recording cannot start.
-   **`stop()`** ends the recording like `Ctrl+C` does. It can be called from any thread.
-   **`summary()`** returns the recording's stats as a dict at any time: the selected representations, then for the `past` and `live` tracks the bytes written, the expected and written segment counts and the missing ranges (segment indexes), and the merge result once merged.
-   **`preview()`** returns the initialization segment followed by the latest video segment: a small MP4 that can be decoded for a thumbnail, or `None` before the first segment. To be told instead of asking, pass `on_preview=callback` and set `downloader.preview_wanted = True` (from any thread): the next video segment written clears the flag and calls `callback(preview())`, once. Set the flag again for another one. The callback runs in the recording's event loop thread, so keep it quick (hand the bytes off instead of decoding them there); an exception in it is logged, not raised.
-   **Logging**: messages go to the `instarec` logger. With `log_context` set, each message is prefixed with `[log_context]` and its record carries it as the `recording` attribute.
-   **Progress bars** are only shown with `RecordOptions(progress=True)`.

### Watching for Lives from Code

`instarec.instagram` holds the push notification watcher that `instarec watch` uses:

```python
import asyncio

from instarec.instagram import Broadcast, Credentials, InstagramSession, LiveWatcher, resolve_user


async def main():
    session = InstagramSession(Credentials("username", "password", "TOTPSEED"), "session.json")
    wanted = {(await resolve_user("alice")).user_id}

    async def on_live(broadcast: Broadcast) -> None:  # runs as its own task
        print(broadcast.username, broadcast.title, broadcast.mpd_url)

    async with LiveWatcher(session, on_live, accept_user=wanted.__contains__):
        await asyncio.Event().wait()
```

-   **`InstagramSession`** logs in with aiograpi and keeps the session (and the device identity) in the given file. A saved session is only checked with one request; a full login happens when it has expired.
-   **`LiveWatcher`** keeps the push connection alive, reconnecting and logging in again as needed. Once it first connects, it also hands over the lives already in progress (one `feed/reels_tray/` request, not repeated on reconnects), so a broadcast can arrive twice: deduplicate by `broadcast_id`. `accept_user(user_id)` filters broadcasts before they are looked up (`None` accepts every live push, and every followed account already live), and `on_state` is called with each `WatcherState` change.
-   **`Broadcast`** has the broadcast and user IDs, username, full name, title, start time, MPD URL and the raw `live/{id}/info/` response; record it with `StreamDownloader(broadcast.mpd_url, ...)`.
