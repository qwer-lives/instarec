# instarec: Instagram Livestream Downloader

`instarec` is a Python-based command-line tool for downloading Instagram livestreams. It is designed to be robust, featuring concurrent downloading of video and audio segments, recovery of past segments, and automatic merging of the final video file.

## Features

-   **Interactive Quality Selection**: Interactively choose from available video and audio stream qualities.
-   **Past and Live Recording**: Downloads both previously broadcasted segments and continues to record the livestream in real-time.
-   **Optimized Performance**: Downloads segments efficiently and merges the final video without needing to re-encode.
-   **Segment Loss Detection**: Can generate a summary file detailing any missing segments from the download.
-   **Flexible Usage**: Use either a direct `.mpd` manifest URL or an Instagram username to start a download.
-   **Customizable**: Offers a wide range of command-line arguments to tailor the downloading process.
-   **Python API**: Record livestreams from your own code with `StreamDownloader`.

## Installation

### Prerequisites

You must have **`ffmpeg`** and **`ffprobe`** installed and accessible in your system's PATH. These are required for merging the final video and audio files.

### Standard Installation

The recommended way to install `instarec` is via pip:

```bash
pip install instarec
```

This will install the tool and make the `instarec` command available in your terminal.

## Usage

You can start a download by providing either a direct `.mpd` URL for a livestream, an Instagram profile link, or an Instagram username.

### Basic Examples

-   **Download from an MPD URL with interactive quality selection and mux to MKV:**
    ```bash
    instarec <mpd_url> my_video.mkv -i
    ```

-   **Download from an MPD URL with the best available quality and mux to MP4:**
    ```bash
    instarec <mpd_url> my_video.mp4
    ```

-   **Download with specific video/audio quality and create a summary file:**
    ```bash
    instarec <mpd_url> my_video.mkv --video-quality <video_id> --summary-file summary.txt
    ```

### Manually Getting the MPD URL

You can manually find the manifest URL (`.mpd`) thourgh the browser:

1.  Open the Instagram livestream in a web browser.
2.  Open the **Developer Tools** (usually by pressing `F12` or `Ctrl+Shift+I`).
3.  Go to the **Network** tab.
4.  In the filter box, type `.mpd` to find the manifest request.
5.  Right-click the request and copy the full URL.

### Using Instagram Usernames (Requires Authentication)

To download by specifying a username, profile link, or user ID, you must authenticate with Instagram. Two authentication methods are supported: **Cookie-based** and **Credentials-based (`instagrapi`)**.

> [!WARNING]
> Instagram is known for flagging accounts that make automated requests. Continuously polling a user's live status **may get your account flagged or temporarily blocked**. Use this feature at your own risk.

#### 1. Cookie-Based Authentication

This method uses session cookies exported from your browser and does not require `instagrapi`.

1.  **Export your Instagram cookies:**

    Log into Instagram in your browser, then export your cookies in **Netscape** format as a `.txt` file using a browser extension such as [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc).

2.  **Pass the cookie file with `--cookies`:**
    ```bash
    instarec <username> my_video.mkv --cookies cookies.txt
    ```

#### 2. Credentials-Based Authentication (instagrapi)

1.  **Install the `instagram` extra:**

    `instagrapi` is an optional dependency used for username/password login. Install it with the `instagram` extra:
    ```bash
    pip install "instarec[instagram]"
    ```

2.  **Configure Credentials:**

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

### Command-Line Arguments

| Argument                 | Short | Description                                                                                   |
| ------------------------ | ----- | --------------------------------------------------------------------------------------------- |
| `url_or_username`        |       | The URL of the `.mpd` manifest, a profile URL, an Instagram username, or a raw user ID.      |
| `output_path`            |       | Destination filepath for the final video. Defaults to `.mkv` if no extension is provided.     |
| `--cookies`              |       | Path to a Netscape-format cookie file for Instagram authentication.                           |
| `--credentials`          |       | Path to a custom `credentials.json` file (overrides default config path).                    |
| `--interactive`          | `-i`  | Interactively select video and audio quality.                                                 |
| `--log-file`             |       | Path to a file to write logs to.                                                              |
| `--summary-file`         |       | Path to a file to write a download summary to.                                                |
| `--summary-file-korean`  |       | Path to a file to write a Korean download summary to.                                         |
| `--summary-json`         |       | Path to a JSON file with machine-readable stats (per-track segments and bytes, merge result). |
| `--verbose`              | `-v`  | Enable verbose (`DEBUG` level) logging.                                                       |
| `--quiet`                | `-q`  | Suppress informational (`INFO` level) logging.                                                |
| `--video-quality`        |       | One or more representation IDs for video, in order of preference.                             |
| `--audio-quality`        |       | One or more representation IDs for audio, in order of preference.                             |
| `--poll-interval`        |       | Seconds to wait between polling the manifest for live segments.                               |
| `--max-search-requests`  |       | Maximum concurrent requests when searching for past segments.                                 |
| `--download-retries`     |       | Number of retries for a failed segment download.                                              |
| `--download-retry-delay` |       | Initial delay in seconds between download retries.                                            |
| `--check-url-retries`    |       | Number of retries for a failed URL check.                                                     |
| `--proxy`                |       | Proxy URL (e.g. `http://user:pass@host:port` or `socks5://host:port`).                         |
| `--no-past`              |       | Do not download past segments, start with the livestream.                                     |
| `--end-stream-miss-threshold` |  | Number of consecutive timestamps to search before assuming the past stream has ended.         |
| `--search-chunk-size`    |       | Number of segments to check for existence in a single batch when searching.                   |
| `--live-end-timeout`     |       | Seconds to wait without a new live segment before assuming the stream has ended.              |
| `--past-segment-delay`   |       | Minimum time in seconds between each past segment download.                                   |
| `--keep-segments`        |       | Do not delete the temporary segments directory after finishing.                               |
| `--ffmpeg-path`          |       | Path to the `ffmpeg` executable.                                                              |
| `--ffprobe-path`         |       | Path to the `ffprobe` executable.                                                             |

### Stopping a Recording

Press `Ctrl+C` (or `Ctrl+Break` on Windows) to stop a recording early: `instarec` stops downloading, merges what it has recorded into the output file and writes the summary files. Press it again to abort without merging; the downloaded segments are kept in the `<output>_segments` directory.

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

-   **`run()`** records until the livestream ends or `stop()` is called, merges the output file and returns the same data as `--summary-json`. It raises `ManifestError` or `InitSegmentError` (both `RecordingError`) when the recording cannot start.
-   **`stop()`** ends the recording like `Ctrl+C` does. It can be called from any thread.
-   **`summary()`** returns the `--summary-json` data at any time during the recording.
-   **`preview()`** returns the initialization segment followed by the latest video segment: a small MP4 that can be decoded for a thumbnail, or `None` before the first segment.
-   **Logging**: messages go to the `instarec` logger. With `log_context` set, each message is prefixed with `[log_context]` and its record carries it as the `recording` attribute.
-   **Progress bars** are only shown with `RecordOptions(progress=True)`.
