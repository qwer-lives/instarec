import asyncio
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import aiohttp
from multidict import CIMultiDictProxy

from .proxy import NETWORK_ERRORS, proxy_connector
from .utils import segment_start

if TYPE_CHECKING:
    from .downloader import StreamDownloader

TIMEOUT = aiohttp.ClientTimeout(total=60, sock_connect=10, sock_read=10)
LIVE_NOT_FOUND_RETRIES = 2  # the manifest can list a segment shortly before it is there
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
)


def client_session(proxy: str | None) -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        connector=proxy_connector(proxy) if proxy else None, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}
    )


async def fetch_url_content(
    session: aiohttp.ClientSession,
    url: str,
    retries: int,
    retry_delay: float,
    log: logging.LoggerAdapter,
    not_found_retries: int = 0,
) -> tuple[bytes | None, CIMultiDictProxy | None]:
    delay = retry_delay
    for attempt in range(retries):
        try:
            async with session.get(url) as response:
                if response.status == 200 and (content := await response.read()):
                    return content, response.headers

                if response.status == 404 and attempt >= not_found_retries:
                    log.warning(f"Not found: {url} (404). Will not retry.")
                    return None, response.headers

                log.warning(f"Failed download attempt for {url} (Status: {response.status})")
                if 400 <= response.status < 500 and response.status not in (404, 429):
                    return None, response.headers

        except NETWORK_ERRORS as e:
            log.warning(f"Error downloading {url} on attempt {attempt + 1}: [{type(e).__name__}] {e}")

        if attempt < retries - 1:
            await asyncio.sleep(delay)
            delay *= 2

    if retries > 1:
        log.error(f"Giving up on downloading {url} after {retries} attempts.")
    return None, None


async def download_file(
    downloader: "StreamDownloader", url: str, path: Path, log: logging.LoggerAdapter
) -> bytes | None:
    content, _ = await fetch_url_content(
        downloader.session, url, downloader.options.download_retries, downloader.options.download_retry_delay, log
    )
    if content:
        await asyncio.to_thread(path.write_bytes, content)
    return content


def segment_url(downloader: "StreamDownloader", kind: str, timestamp: int) -> str:
    return urljoin(downloader.mpd_url, downloader.stream_info[kind]["media"].replace("$Time$", str(timestamp)))


def _append_pair(video_path: Path, video: bytes, audio_path: Path, audio: bytes) -> None:
    for path, data in ((video_path, video), (audio_path, audio)):
        size = path.stat().st_size if path.exists() else 0
        try:
            with path.open("ab") as f:
                f.write(data)
        except OSError:
            os.truncate(path, size)  # ffmpeg can't read past a partial segment
            raise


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
    not_found_retries = LIVE_NOT_FOUND_RETRIES if track == "live" else 0
    (video_content, _), (audio_content, _) = await asyncio.gather(
        *(
            fetch_url_content(
                downloader.session,
                segment_url(downloader, kind, timestamp),
                downloader.options.download_retries,
                downloader.options.download_retry_delay,
                log,
                not_found_retries,
            )
            for kind in ("video", "audio")
        )
    )
    if video_content and audio_content:
        log.debug(f"Downloaded segment pair for t={timestamp}")
        await asyncio.to_thread(_append_pair, video_path, video_content, audio_path, audio_content)
        video_start, audio_start = segment_start(video_content), segment_start(audio_content)
        if video_start is not None and audio_start is not None:
            downloader.video_offsets.setdefault(track, video_start - audio_start)
        downloader.bytes_written[track] += len(video_content) + len(audio_content)
        downloader.segment_results[track].append((timestamp, True))
        downloader.latest_video[track] = video_content
        downloader.latest_audio[track] = audio_content
        if downloader.preview_wanted and downloader.on_preview:
            downloader.preview_wanted = False
            _call_on_preview(downloader, log)
        return video_content
    log.warning(f"Failed to download one or both segments for t={timestamp}")
    downloader.segment_results[track].append((timestamp, False))
    return video_content
