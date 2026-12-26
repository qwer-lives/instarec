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
    last_queued_t = downloader.stream_info["initial_t"]
    downloader.live_download_queue.put_nowait((last_queued_t, False))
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

            timestamps = mpd.segment_timestamps(root) if root is not None else []
            # The manifest lists only a few seconds: without a known segment, others may have come and gone unseen
            after_gap = last_queued_t not in timestamps
            for t in timestamps:
                # An ended live lists more segments, also ones that were already recovered after a gap
                if t > last_queued_t:
                    last_new_segment_time = loop.time()
                    last_queued_t = t
                    downloader.live_download_queue.put_nowait((t, after_gap))
                    after_gap = False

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
    next_t = downloader.stream_info["initial_t"]
    try:
        while (queued := await downloader.live_download_queue.get()) is not None:
            timestamp, after_gap = queued
            if after_gap and next_t < timestamp:
                log.LIVE_DL.warning(f"The manifest skipped t={next_t} to t={timestamp}. Recovering what is in between.")
                await past.follow_segments(downloader, next_t, timestamp, "live", progress_bar, log.LIVE_DL)
            following_t = await past.follow_segments(
                downloader, timestamp, timestamp + 1, "live", progress_bar, log.LIVE_DL
            )
            next_t = following_t or timestamp + 1
        log.LIVE_DL.info("Stop signal received, ending live downloads.")
    finally:
        progress_bar.close()
