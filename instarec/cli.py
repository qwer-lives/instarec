import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from tqdm import tqdm

from . import instagram, log, loss_check
from .downloader import StreamDownloader
from .interactive import interactive_stream_selection
from .options import RecordOptions


class TqdmStreamHandler(logging.StreamHandler):
    def emit(self, record):
        try:
            msg = self.format(record)
            tqdm.write(msg, file=self.stream)
            self.flush()
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            self.handleError(record)


class TaskNameFilter(logging.Filter):
    def filter(self, record):
        if not hasattr(record, "task_name"):
            record.task_name = "SYSTEM"
        return True


def get_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download Instagram live streams.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    defaults = RecordOptions()

    try:
        app_version = version("instarec")
    except PackageNotFoundError:
        app_version = "unknown"

    parser.add_argument("--version", action="version", version=f"%(prog)s {app_version}")

    parser.add_argument(
        "url_or_username",
        help=(
            "The URL of the .mpd manifest, a raw Instagram username, or a raw Instagram user ID "
            "(usernames and IDs need --cookies or credentials.json)."
        ),
    )
    parser.add_argument(
        "output_path",
        help="The destination filepath for the final video, including extension (e.g., video.mkv, video.mp4).",
    )

    parser.add_argument(
        "-i", "--interactive", action="store_true", help="Interactively select video and audio quality from a list."
    )

    auth_group = parser.add_argument_group("Authentication")
    auth_group.add_argument(
        "--cookies",
        metavar="COOKIES_FILE",
        help=(
            "Path to a Netscape-format cookie file for Instagram authentication. "
            "Alternative to logging in with credentials.json."
        ),
    )
    auth_group.add_argument(
        "--credentials",
        metavar="CREDENTIALS_FILE",
        help=(
            "Path to credentials.json containing username, password, and optional totp_seed. "
            "Defaults to standard user config directory."
        ),
    )

    log_group = parser.add_argument_group("Logging")
    log_group.add_argument("--log-file", help="Path to a file to write logs to.")
    log_group.add_argument("--summary-file", help="Path to a file to write a download summary to.")
    log_group.add_argument("--summary-file-korean", help="Path to a file to write a Korean download summary to.")
    log_group.add_argument(
        "--summary-json",
        help="Path to a JSON file with machine-readable download stats (per-track segments and bytes, merge result).",
    )
    verbosity_group = log_group.add_mutually_exclusive_group()
    verbosity_group.add_argument("-v", "--verbose", action="store_true", help="Enable verbose (DEBUG level) logging.")
    verbosity_group.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress informational (INFO level) logging, shows only warnings and errors.",
    )

    sel_group = parser.add_argument_group("Stream Selection")
    sel_group.add_argument(
        "--video-quality",
        nargs="+",
        help="One or more representation IDs to try for video, in order of preference. Overridden by --interactive.",
    )
    sel_group.add_argument(
        "--audio-quality",
        nargs="+",
        help="One or more representation IDs to try for audio, in order of preference. Overridden by --interactive.",
    )

    net_group = parser.add_argument_group("Network Settings")
    net_group.add_argument(
        "--poll-interval",
        type=float,
        default=defaults.poll_interval,
        help="Seconds to wait between polling the manifest for live segments.",
    )
    net_group.add_argument(
        "--max-search-requests",
        type=int,
        default=defaults.max_search_requests,
        help="Maximum number of concurrent requests when searching for past segments.",
    )
    net_group.add_argument(
        "--download-retries",
        type=int,
        default=defaults.download_retries,
        help="Number of retries for a failed segment download.",
    )
    net_group.add_argument(
        "--download-retry-delay",
        type=float,
        default=defaults.download_retry_delay,
        help="Initial delay in seconds between download retries (exponential backoff).",
    )
    net_group.add_argument(
        "--check-url-retries",
        type=int,
        default=defaults.check_url_retries,
        help="Number of retries for a failed URL check (HEAD request).",
    )
    net_group.add_argument(
        "--proxy",
        type=str,
        default=defaults.proxy,
        help="Proxy URL (e.g. http://user:pass@host:port or socks5://host:port).",
    )

    stream_group = parser.add_argument_group("Stream Logic")
    stream_group.add_argument(
        "--no-past", action="store_true", help="Do not download past segments, start with the live stream."
    )
    stream_group.add_argument(
        "--end-stream-miss-threshold",
        type=int,
        default=defaults.end_stream_miss_threshold,
        help="Number of consecutive timestamps to search for a segment before assuming the past stream has ended.",
    )
    stream_group.add_argument(
        "--search-chunk-size",
        type=int,
        default=defaults.search_chunk_size,
        help="Number of segments to check for existence in a single batch when searching.",
    )
    stream_group.add_argument(
        "--live-end-timeout",
        type=float,
        default=defaults.live_end_timeout,
        help="Seconds to wait without a new live segment before assuming the stream has ended.",
    )
    stream_group.add_argument(
        "--past-segment-delay",
        type=float,
        default=defaults.past_segment_delay,
        help="Minimum time in seconds between the start of each past segment download.",
    )

    output_group = parser.add_argument_group("Output Settings")
    output_group.add_argument(
        "--keep-segments", action="store_true", help="Do not delete the temporary segments directory after finishing."
    )
    output_group.add_argument("--ffmpeg-path", default=defaults.ffmpeg_path, help="Path to the ffmpeg executable.")
    output_group.add_argument("--ffprobe-path", default=defaults.ffprobe_path, help="Path to the ffprobe executable.")

    return parser


def configure_logging(args: argparse.Namespace):
    log_level = logging.INFO
    if args.verbose:
        log_level = logging.DEBUG
    elif args.quiet:
        log_level = logging.WARNING

    log_handlers: list[logging.Handler] = [TqdmStreamHandler()]
    if args.log_file:
        log_handlers.append(logging.FileHandler(args.log_file))

    task_filter = TaskNameFilter()
    for handler in log_handlers:
        handler.addFilter(task_filter)

    logging.basicConfig(
        level=log_level, format="%(asctime)s - %(levelname)s - [%(task_name)s] - %(message)s", handlers=log_handlers
    )

    if not args.verbose:
        for name in ("aiograpi", "private_request", "public_request", "graphql_request"):
            logging.getLogger(name).setLevel(logging.WARNING)


def record_options(args: argparse.Namespace) -> RecordOptions:
    return RecordOptions(
        poll_interval=args.poll_interval,
        max_search_requests=args.max_search_requests,
        download_retries=args.download_retries,
        download_retry_delay=args.download_retry_delay,
        check_url_retries=args.check_url_retries,
        proxy=args.proxy,
        end_stream_miss_threshold=args.end_stream_miss_threshold,
        search_chunk_size=args.search_chunk_size,
        live_end_timeout=args.live_end_timeout,
        no_past=args.no_past,
        past_segment_delay=args.past_segment_delay,
        keep_segments=args.keep_segments,
        ffmpeg_path=args.ffmpeg_path,
        ffprobe_path=args.ffprobe_path,
        preferred_video_ids=args.video_quality,
        preferred_audio_ids=args.audio_quality,
        progress=True,
    )


def write_summaries(downloader: StreamDownloader, args: argparse.Namespace):
    if args.summary_file:
        loss_check.create_summary_file(downloader, Path(args.summary_file))
    if args.summary_file_korean:
        loss_check.create_korean_summary_file(downloader, Path(args.summary_file_korean))
    if args.summary_json:
        loss_check.create_json_summary(downloader, Path(args.summary_json))


@contextlib.contextmanager
def stop_on_interrupt(downloader: StreamDownloader):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def interrupt():
        if downloader.stop_event.is_set():
            log.MAIN.warning("Aborting download.")
            task.cancel()
        else:
            log.MAIN.warning("Stopping download and merging what was recorded. Press Ctrl+C again to abort.")
            downloader.stop()

    signals = [signal.SIGINT, signal.SIGBREAK] if sys.platform == "win32" else [signal.SIGINT]
    previous = {sig: signal.signal(sig, lambda *_: loop.call_soon_threadsafe(interrupt)) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


async def main(args: argparse.Namespace) -> None:
    downloader = StreamDownloader(args.url_or_username, args.output_path, record_options(args))
    try:
        with stop_on_interrupt(downloader):
            await downloader.run()
    finally:
        await asyncio.to_thread(write_summaries, downloader, args)


async def resolve_mpd_url(
    identifier: str, cookie_file: str | None, proxy: str | None, credentials_file: str | None = None
) -> str:
    async with instagram.get_client(cookie_file=cookie_file, proxy=proxy, credentials_file=credentials_file) as client:
        return await client.get_mpd(identifier)


def main_entry():
    parser = get_argument_parser()
    args = parser.parse_args()

    configure_logging(args)

    if not Path(args.output_path).suffix:
        args.output_path += ".mkv"
        log.MAIN.info(f"No output file extension provided. Defaulting to: {args.output_path}")

    input_value: str = args.url_or_username
    mpd_url = ""

    if "live-dash" in input_value.lower() and ".mpd" in input_value.lower():
        mpd_url = input_value
    else:
        try:
            mpd_url = asyncio.run(
                resolve_mpd_url(
                    input_value,
                    args.cookies,
                    args.proxy,
                    credentials_file=getattr(args, "credentials", None),
                )
            )
        except (instagram.UserNotLiveError, instagram.UserNotFoundError) as e:
            log.MAIN.error(f"Not Found error: {e}")
            sys.exit(1)
        except instagram.AuthError as e:
            log.MAIN.error(f"Authentication error: {e}")
            sys.exit(1)
        except ImportError as e:
            log.MAIN.error(str(e))
            sys.exit(1)
        except Exception as e:
            log.MAIN.error(f"Unexpected error: {e}")
            sys.exit(1)

    if args.interactive:
        try:
            selections = asyncio.run(interactive_stream_selection(mpd_url))
            args.video_quality = [selections["video_id"]]
            if selections["audio_id"]:
                args.audio_quality = [selections["audio_id"]]
        except (KeyboardInterrupt, asyncio.CancelledError):
            log.MAIN.warning("Stream selection cancelled by user.")
            sys.exit(0)
        except Exception as e:
            log.MAIN.error(f"Failed to fetch streams for interactive selection: {e}")
            sys.exit(1)

    args.url_or_username = mpd_url

    try:
        asyncio.run(main(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.MAIN.warning("Download interrupted by user.")
    except Exception as e:
        log.MAIN.error(f"A critical error occurred: {e}", exc_info=True)
