import asyncio
import contextlib
from typing import TYPE_CHECKING

from . import io, log, mpd
from .progress_bar import ProgressBar

if TYPE_CHECKING:
    from .downloader import StreamDownloader


async def poll_live_manifest(downloader: "StreamDownloader"):
    log.LIVE_POLL.info("Starting live manifest poller.")
    queued_live_timestamps: set[int] = set()
    last_new_segment_time: float | None = None

    while True:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(downloader.stop_event.wait(), downloader.options.poll_interval)
        if downloader.stop_event.is_set():
            log.LIVE_POLL.info("Stop requested. Shutting down live poller.")
            await downloader.live_download_queue.put(None)
            break

        root, is_ended = await mpd.fetch_and_parse_mpd(
            downloader.session,
            downloader.mpd_url,
            downloader.options.download_retries,
            downloader.options.download_retry_delay,
        )

        if root is not None:
            timeline = root.find(".//mpd:SegmentTimeline", namespaces=mpd.NS)
            if timeline is not None:
                found_new_segment = False
                for segment in timeline.findall("mpd:S", namespaces=mpd.NS):
                    t = int(segment.get("t", 0))
                    if t >= downloader.stream_info["initial_t"] and t not in queued_live_timestamps:
                        found_new_segment = True
                        queued_live_timestamps.add(t)
                        await downloader.live_download_queue.put(t)

                if found_new_segment:
                    last_new_segment_time = asyncio.get_running_loop().time()
                elif last_new_segment_time is not None:
                    time_since_last_segment = asyncio.get_running_loop().time() - last_new_segment_time
                    if time_since_last_segment > downloader.options.live_end_timeout:
                        log.LIVE_POLL.info(
                            f"No new segments for {time_since_last_segment:.2f}s. "
                            "Assuming stream has ended. Shutting down live poller."
                        )
                        await downloader.live_download_queue.put(None)
                        break
        elif not is_ended:
            log.LIVE_POLL.warning("Failed to fetch or parse live manifest, continuing...")

        if is_ended:
            log.LIVE_POLL.info(
                "Stream has ended (detected 'x-fb-video-broadcast-ended' header). Shutting down live poller."
            )
            await downloader.live_download_queue.put(None)
            break


async def process_live_downloads(downloader: "StreamDownloader"):
    log.LIVE_DL.info("Starting live segment downloader.")

    downloader.video_live_path.touch()
    downloader.audio_live_path.touch()

    progress_bar = ProgressBar("LIVE STREAM", disable=not downloader.options.progress)
    last_live_t = downloader.stream_info["initial_t"]
    try:
        while True:
            timestamp = await downloader.live_download_queue.get()
            if timestamp is None:
                log.LIVE_DL.info("Stop signal received, ending live downloads.")
                downloader.live_download_queue.task_done()
                break

            progress_bar.update(timestamp - last_live_t)
            last_live_t = timestamp

            downloader.total_expected_segments += 1
            was_successful = await io.download_and_append_segment(
                downloader, timestamp, "live", downloader.video_live_path, downloader.audio_live_path, log.LIVE_DL
            )
            if was_successful:
                if downloader.first_segment_t is None or timestamp < downloader.first_segment_t:
                    downloader.first_segment_t = timestamp
            else:
                downloader.missing_segment_timestamps.add(timestamp)

            downloader.live_download_queue.task_done()
    finally:
        if progress_bar is not None:
            progress_bar.close()
