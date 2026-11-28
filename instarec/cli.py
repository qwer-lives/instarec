import argparse
import asyncio
import contextlib
import dataclasses
import logging
import signal
import sys
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from tqdm import tqdm

from . import instagram, log, watch
from .downloader import StreamDownloader
from .instagram.credentials import CONFIG_DIR
from .interactive import interactive_stream_selection
from .options import RecordOptions
from .utils import segments_line

COMMANDS = ("record", "watch")
TOP_LEVEL_FLAGS = ("-h", "--help", "--version")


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


def _common_options() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    auth_group = parser.add_argument_group("Authentication")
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
    verbosity_group = log_group.add_mutually_exclusive_group()
    verbosity_group.add_argument("-v", "--verbose", action="store_true", help="Enable verbose (DEBUG level) logging.")
    verbosity_group.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress informational (INFO level) logging, shows only warnings and errors.",
    )
    return parser


def _recording_options() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    defaults = RecordOptions()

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
    return parser


def get_argument_parser() -> argparse.ArgumentParser:
    try:
        app_version = version("instarec")
    except PackageNotFoundError:
        app_version = "unknown"

    parser = argparse.ArgumentParser(
        description="Download Instagram live streams.",
        epilog="Without a command, `record` is implied: `instarec <url_or_username> <output_path>` records one live.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {app_version}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="{record,watch}")
    parents = [_common_options(), _recording_options()]

    record_parser = commands.add_parser(
        "record",
        parents=parents,
        help="Record one live now (the default command).",
        description="Record one Instagram live from its .mpd URL or the broadcaster's username, profile URL or ID.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    record_parser.add_argument(
        "url_or_username",
        help=(
            "The URL of the .mpd manifest, a raw Instagram username, or a raw Instagram user ID "
            "(usernames and IDs need --cookies or credentials.json)."
        ),
    )
    record_parser.add_argument(
        "output_path",
        help="The destination filepath for the final video, including extension (e.g., video.mkv, video.mp4).",
    )
    record_parser.add_argument(
        "-i", "--interactive", action="store_true", help="Interactively select video and audio quality from a list."
    )
    record_parser.add_argument(
        "--wait",
        action="store_true",
        help="If the user isn't live, wait for their next live (push notification) and record it. Needs credentials.",
    )
    record_parser.add_argument(
        "--cookies",
        metavar="COOKIES_FILE",
        help=(
            "Path to a Netscape-format cookie file for Instagram authentication. "
            "Alternative to logging in with credentials.json."
        ),
    )

    watch_parser = commands.add_parser(
        "watch",
        parents=parents,
        help="Record every live of the given accounts as it starts.",
        description=(
            "Listen for Instagram live push notifications (FBNS) and record every live of the targets as it starts. "
            "The account in credentials.json must follow the targets with live notifications enabled."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    watch_parser.add_argument("targets", nargs="*", metavar="TARGET", help="Usernames, profile URLs or user IDs.")
    watch_group = watch_parser.add_argument_group("Watching")
    watch_group.add_argument(
        "--any", action="store_true", help="Record every live the account gets a notification for, instead of targets."
    )
    watch_group.add_argument(
        "--targets-file", type=Path, help="A file with one target per line (# comments), reloaded when it changes."
    )
    watch_group.add_argument(
        "-o",
        "--output",
        default=watch.DEFAULT_TEMPLATE,
        help="Output path template: {username} {user_id} {full_name} {broadcast_id} {title} {date:%%Y%%m%%d…}.",
    )
    watch_group.add_argument("--max-concurrent", type=int, help="Maximum simultaneous recordings; no limit if not set.")
    watch_group.add_argument("--log-dir", type=Path, help="Also write a log file per recording to this directory.")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and argv[0] not in TOP_LEVEL_FLAGS:
        argv.insert(0, "record")
    parser = get_argument_parser()
    args = parser.parse_args(argv)

    if args.command == "record" and args.wait and args.cookies:
        parser.error("--wait listens for push notifications, which need credentials.json, not --cookies.")
    if args.command == "watch":
        if args.any and (args.targets or args.targets_file):
            parser.error("--any records every live, so it can't be combined with targets or --targets-file.")
        if not (args.any or args.targets or args.targets_file):
            parser.error("give the targets to watch, --targets-file, or --any.")
        if args.max_concurrent is not None and args.max_concurrent < 1:
            parser.error("--max-concurrent must be at least 1.")
        try:
            watch.check_template(args.output)
        except ValueError as e:
            parser.error(str(e))
    return args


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

    logging.basicConfig(level=log_level, format=log.FORMAT, handlers=log_handlers)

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
        preferred_video_ids=args.video_quality,
        preferred_audio_ids=args.audio_quality,
        progress=args.command == "record",
    )


@contextlib.contextmanager
def stop_on_interrupt(stop: Callable[[], None], stopping_message: str, abort_message: str):
    """The first SIGINT (or SIGBREAK on Windows) calls `stop()`; the second cancels the current task."""
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    stopping = False

    def interrupt():
        nonlocal stopping
        if stopping:
            log.MAIN.warning(abort_message)
            task.cancel()
        else:
            stopping = True
            log.MAIN.warning(stopping_message)
            stop()

    signals = [signal.SIGINT, signal.SIGBREAK] if sys.platform == "win32" else [signal.SIGINT]
    previous = {sig: signal.signal(sig, lambda *_: loop.call_soon_threadsafe(interrupt)) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


async def record(args: argparse.Namespace, mpd_url: str) -> None:
    downloader = StreamDownloader(mpd_url, args.output_path, record_options(args))
    with stop_on_interrupt(
        downloader.stop,
        "Stopping download and merging what was recorded. Press Ctrl+C again to abort.",
        "Aborting download.",
    ):
        summary = await downloader.run()
    log.SUMMARY.info(f"Segments recorded: {segments_line(summary)}.")


async def resolve_mpd_url(args: argparse.Namespace) -> str | None:
    """The MPD URL to record: the input itself if it is one, else the live of the given username / profile / user ID."""
    identifier: str = args.url_or_username
    if "live-dash" in identifier.lower() and ".mpd" in identifier.lower():
        return identifier
    try:
        async with instagram.get_client(
            cookie_file=args.cookies, proxy=args.proxy, credentials_file=args.credentials
        ) as client:
            user_id = await client.user_id_of(identifier)
            try:
                return await client.get_mpd(user_id)
            except instagram.UserNotLiveError:
                if not args.wait:
                    log.MAIN.error(f"Not Found error: {identifier} is not currently live.")
                    return None
            log.MAIN.info(f"{identifier} is not live. Waiting for their next live (--wait)...")
            broadcast = await watch.wait_for_live(client.session, user_id)
            log.MAIN.info(f"{identifier} went live: {broadcast.title or 'no title'}.")
            return broadcast.mpd_url
    except instagram.UserNotFoundError as e:
        log.MAIN.error(f"Not Found error: {e}")
    except instagram.AuthError as e:
        log.MAIN.error(f"Authentication error: {e}")
    except Exception as e:
        log.MAIN.error(f"Unexpected error: {e}")
    return None


async def main(args: argparse.Namespace) -> int:
    mpd_url = await resolve_mpd_url(args)
    if mpd_url is None:
        return 1

    if args.interactive:
        try:
            selections = await interactive_stream_selection(mpd_url)
        except Exception as e:
            log.MAIN.error(f"Failed to fetch streams for interactive selection: {e}")
            return 1
        args.video_quality = [selections["video_id"]]
        if selections["audio_id"]:
            args.audio_quality = [selections["audio_id"]]

    await record(args, mpd_url)
    return 0


async def watch_main(args: argparse.Namespace) -> int:
    credentials_path = Path(args.credentials) if args.credentials else CONFIG_DIR / "credentials.json"
    try:
        credentials = await asyncio.to_thread(instagram.load_credentials, credentials_path)
    except (FileNotFoundError, instagram.AuthError) as e:
        log.MAIN.error(str(e))
        return 1
    if not credentials.totp_seed:
        log.MAIN.warning("credentials.json has no totp_seed: logging in fails if Instagram asks for 2FA.")

    targets = None
    if not args.any:
        targets = watch.Targets(args.targets, args.targets_file, CONFIG_DIR / "user_ids.json", args.proxy)
        await targets.load()
        if not targets.user_ids and not args.targets_file:
            log.MAIN.error("None of the targets could be resolved.")
            return 1

    session = instagram.InstagramSession(credentials, CONFIG_DIR / "session.json", args.proxy)
    options = dataclasses.replace(record_options(args), progress=False)
    recordings = watch.Recordings(options, args.output, args.max_concurrent, args.log_dir)
    stop_event = asyncio.Event()
    with stop_on_interrupt(
        stop_event.set,
        "Stopping: no new recordings; running ones stop and merge. Press Ctrl+C again to abort.",
        "Aborting the recordings.",
    ):
        await watch.watch(session, targets, recordings, stop_event)
    return 0


def main_entry():
    args = parse_args()
    configure_logging(args)

    if args.command == "record" and not Path(args.output_path).suffix:
        args.output_path += ".mkv"
        log.MAIN.info(f"No output file extension provided. Defaulting to: {args.output_path}")

    try:
        sys.exit(asyncio.run(main(args) if args.command == "record" else watch_main(args)))
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.MAIN.warning("Interrupted by user.")
    except Exception as e:
        log.MAIN.error(f"A critical error occurred: {e}", exc_info=True)
        sys.exit(1)
