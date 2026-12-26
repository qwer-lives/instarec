import asyncio
import contextlib
from typing import TYPE_CHECKING

from . import log, mpd, past
from .progress_bar import ProgressBar

if TYPE_CHECKING:
    from .downloader import StreamDownloader


async def poll_live_manifest(downloader: "StreamDownloader"):
    log.LIVE_POLL.info("Starting live manifest poller.")
    loop = asyncio.get_running_loop()
    queued_live_timestamps: set[int] = set()
    last_new_segment_time = loop.time()

    try:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(downloader.stop_event.wait(), downloader.options.poll_interval)
            if downloader.stop_event.is_set():
                log.LIVE_POLL.info("Stop requested. Shutting down live poller.")
                return

            # A single attempt: the next poll is the retry
            root, is_ended = await mpd.fetch_and_parse_mpd(downloader.session, downloader.mpd_url, 1, 0)

            for t in mpd.segment_timestamps(root) if root is not None else []:
                if t >= downloader.stream_info["initial_t"] and t not in queued_live_timestamps:
                    last_new_segment_time = loop.time()
                    queued_live_timestamps.add(t)
                    downloader.live_download_queue.put_nowait(t)

            if is_ended:
                log.LIVE_POLL.info(
                    "Stream has ended (detected 'x-fb-video-broadcast-ended' header). Shutting down live poller."
                )
                return

            time_since_last_segment = loop.time() - last_new_segment_time
            if time_since_last_segment > downloader.options.live_end_timeout:
                log.LIVE_POLL.info(
                    f"No new segments for {time_since_last_segment:.2f}s. "
                    "Assuming stream has ended. Shutting down live poller."
                )
                return
    finally:
        downloader.live_download_queue.put_nowait(None)


async def process_live_downloads(downloader: "StreamDownloader"):
    log.LIVE_DL.info("Starting live segment downloader.")

    progress_bar = ProgressBar("LIVE STREAM", disable=not downloader.options.progress)
    try:
        while (timestamp := await downloader.live_download_queue.get()) is not None:
            await past.follow_segments(downloader, timestamp, timestamp + 1, "live", progress_bar, log.LIVE_DL)
        log.LIVE_DL.info("Stop signal received, ending live downloads.")
    finally:
        progress_bar.close()
