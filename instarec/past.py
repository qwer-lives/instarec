import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

import aiohttp

from . import io, log
from .progress_bar import ProgressBar
from .proxy import NETWORK_ERRORS
from .utils import next_segment_time

if TYPE_CHECKING:
    from .downloader import StreamDownloader

HEAD_TIMEOUT = aiohttp.ClientTimeout(total=3)


async def check_url_exists(
    downloader: "StreamDownloader", url: str, timestamp: int, semaphore: asyncio.Semaphore
) -> int | None:
    async with semaphore:
        for attempt in range(downloader.options.check_url_retries):
            if attempt:
                await asyncio.sleep(0.5)
            with contextlib.suppress(*NETWORK_ERRORS, RuntimeError):
                async with downloader.session.head(url, timeout=HEAD_TIMEOUT) as response:
                    if response.status == 200:
                        return timestamp
                    if 400 <= response.status < 500 and response.status != 429:
                        return None
    return None


async def search_forwards_for_next_segment(downloader: "StreamDownloader", start_t: int, end_t: int) -> int | None:
    log.SEARCH.info(f"Searching for next segment from t={start_t}...")
    options = downloader.options
    end_t = min(end_t, start_t + options.end_stream_miss_threshold)
    semaphore = asyncio.Semaphore(options.max_search_requests)

    all_tasks = []
    try:
        for chunk_start in range(start_t, end_t, options.search_chunk_size):
            if downloader.stop_event.is_set():
                log.SEARCH.info("Stop requested. Ending search.")
                return None
            chunk_end = min(chunk_start + options.search_chunk_size, end_t)
            log.SEARCH.debug(f"Searching in range t=[{chunk_start}, {chunk_end})...")

            chunk_tasks = [
                asyncio.create_task(check_url_exists(downloader, io.segment_url(downloader, "video", t), t, semaphore))
                for t in range(chunk_start, chunk_end)
            ]
            all_tasks.extend(chunk_tasks)

            for task in chunk_tasks:
                result = await task
                if result is not None:
                    log.SEARCH.info(f"Found first available segment at t={result}.")
                    return result
    finally:
        log.SEARCH.debug(f"Cleaning up {len(all_tasks)} search tasks.")
        for task in all_tasks:
            task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)

    log.SEARCH.warning(f"Could not find any segment between t={start_t} and t={end_t}.")
    return None


async def _next_available_segment(
    downloader: "StreamDownloader", timestamp: int, duration: int | None, end_t: int
) -> int | None:
    if duration is not None:
        # Durations vary by 1 ms because of rounding
        for t in (timestamp + duration, timestamp + duration - 1, timestamp + duration + 1):
            url = io.segment_url(downloader, "video", t)
            if timestamp < t < end_t and await check_url_exists(downloader, url, t, asyncio.Semaphore(1)) is not None:
                return t
    return await search_forwards_for_next_segment(downloader, timestamp + 1, end_t)


async def follow_segments(
    downloader: "StreamDownloader",
    start_t: int,
    end_t: int,
    track: str,
    progress_bar: ProgressBar,
    log: logging.LoggerAdapter,
    delay: float = 0,
) -> int | None:
    """Download the segments from `start_t` until `end_t`, each one naming the time of the next.

    Returns the time of the segment after the last one, if known.
    """
    video_path, audio_path = downloader.track_paths[track]
    loop = asyncio.get_running_loop()
    current_t: int | None = start_t
    duration: int | None = None
    while current_t is not None and current_t < end_t:
        loop_start_time = loop.time()
        video_segment = await io.download_and_append_segment(downloader, current_t, track, video_path, audio_path, log)
        next_t = next_segment_time(video_segment) if video_segment else None
        if next_t is not None and next_t > current_t:
            duration = next_t - current_t
        elif current_t + 1 < end_t:
            log.warning(f"Can't tell which segment follows t={current_t}. Searching for the next available...")
            next_t = await _next_available_segment(downloader, current_t, duration, end_t)
        if next_t is not None:
            progress_bar.update(next_t - current_t)
        current_t = next_t

        if downloader.stop_event.is_set():
            break
        wait_time = delay - (loop.time() - loop_start_time)
        if wait_time > 0:
            await asyncio.sleep(wait_time)
    return current_t


async def download_past_segments(downloader: "StreamDownloader"):
    log.PAST.info("Starting past segment downloader.")

    initial_t = downloader.stream_info["initial_t"]
    current_t = downloader.stream_info.get("publish_frame_time")
    if current_t is None:
        log.PAST.info("MPD doesn't have publishFrameTime, starting search.")
        current_t = await search_forwards_for_next_segment(downloader, 0, initial_t)
    elif current_t < initial_t:
        log.PAST.debug(f"MPD has publishFrameTime={current_t}. Starting from here.")
        url = io.segment_url(downloader, "video", current_t)
        if await check_url_exists(downloader, url, current_t, asyncio.Semaphore(1)) is None:
            # The first segment can start a few ms after publishFrameTime (e.g. 5018 vs 5000): not a missing segment
            log.PAST.info(f"No segment at publishFrameTime={current_t}. Searching for the first one...")
            current_t = await search_forwards_for_next_segment(downloader, current_t, initial_t)

    if current_t is None:
        log.PAST.error("Could not find any past segments. Aborting past download task.")
        return

    progress_bar = ProgressBar("PAST STREAM", total=initial_t - current_t, disable=not downloader.options.progress)
    try:
        await follow_segments(
            downloader, current_t, initial_t, "past", progress_bar, log.PAST, downloader.options.past_segment_delay
        )
    finally:
        progress_bar.close()

    log.PAST.info("Past segment download task finished.")
