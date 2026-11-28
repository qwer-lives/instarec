import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import aiohttp
from aiohttp.client_reqrep import CIMultiDictProxy

if TYPE_CHECKING:
    from .downloader import StreamDownloader


async def fetch_url_content(
    session: aiohttp.ClientSession,
    url: str,
    retries: int,
    retry_delay: float,
    log: logging.LoggerAdapter,
) -> tuple[bytes | None, CIMultiDictProxy | None]:
    delay = retry_delay
    for attempt in range(retries):
        try:
            async with session.get(url, timeout=10) as response:
                if response.status == 200:
                    return await response.read(), response.headers

                if response.status == 404:
                    log.warning(f"Segment not found at {url} (404 Not Found). Will not retry.")
                    return None, response.headers

                log.warning(f"Failed download attempt for {url} (Status: {response.status})")
                if 400 <= response.status < 500 and response.status != 429:
                    break

        except (TimeoutError, aiohttp.ClientError) as e:
            log.warning(f"Error downloading {url} on attempt {attempt + 1}: [{type(e).__name__}] {e}")

        if attempt < retries - 1:
            await asyncio.sleep(delay)
            delay *= 2

    log.error(f"Giving up on downloading {url} after {retries} attempts.")
    return None, None


async def download_file(
    downloader: "StreamDownloader", url: str, path: Path, log: logging.LoggerAdapter
) -> bytes | None:
    content, _ = await fetch_url_content(
        downloader.session, url, downloader.options.download_retries, downloader.options.download_retry_delay, log
    )
    if content:
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, content)
    return content


def _append_pair(video_path: Path, video: bytes, audio_path: Path, audio: bytes) -> None:
    for path, data in ((video_path, video), (audio_path, audio)):
        with path.open("ab") as f:
            f.write(data)


def _call_on_preview(downloader: "StreamDownloader", log: logging.LoggerAdapter) -> None:
    try:
        downloader.on_preview(downloader.preview())
    except Exception:
        log.exception("The on_preview callback failed.")


async def download_and_append_segment(
    downloader: "StreamDownloader",
    timestamp: int,
    track: str,
    video_path: Path,
    audio_path: Path,
    log: logging.LoggerAdapter,
) -> bytes | None:
    """Download and append the video/audio pair at `timestamp`; returns the video segment, or None if either failed."""
    video_url = urljoin(downloader.base_url, downloader.stream_info["video"]["media"].replace("$Time$", str(timestamp)))
    audio_url = urljoin(downloader.base_url, downloader.stream_info["audio"]["media"].replace("$Time$", str(timestamp)))
    retries, retry_delay = downloader.options.download_retries, downloader.options.download_retry_delay
    results = await asyncio.gather(
        fetch_url_content(downloader.session, video_url, retries, retry_delay, log),
        fetch_url_content(downloader.session, audio_url, retries, retry_delay, log),
    )

    video_content, _ = results[0]
    audio_content, _ = results[1]

    if video_content and audio_content:
        log.debug(f"Downloaded segment pair for t={timestamp}")
        await asyncio.to_thread(_append_pair, video_path, video_content, audio_path, audio_content)
        downloader.bytes_written[track] += len(video_content) + len(audio_content)
        downloader.segment_results[track].append((timestamp, True))
        downloader.latest_video[track] = video_content
        if downloader.preview_wanted and downloader.on_preview:
            downloader.preview_wanted = False
            _call_on_preview(downloader, log)
        return video_content
    log.warning(f"Failed to download one or both segments for t={timestamp}")
    downloader.segment_results[track].append((timestamp, False))
    return None
