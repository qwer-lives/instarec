import asyncio
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp

from . import io, live, log, merger, mpd, past
from .exceptions import InitSegmentError, ManifestError
from .options import RecordOptions
from .proxy import proxy_connector, redact_proxy_url


def _track_summary(name: str, results: list[tuple[int, bool]], bytes_written: int) -> dict:
    ordered = sorted(results)
    missing = [index for index, (_, ok) in enumerate(ordered) if not ok]
    ranges: list[list[int]] = []
    for index in missing:
        if ranges and ranges[-1][1] == index - 1:
            ranges[-1][1] = index
        else:
            ranges.append([index, index])
    return {
        "name": name,
        "bytes": bytes_written,
        "expected": len(ordered),
        "written": len(ordered) - len(missing),
        "missing_ranges": ranges,
        "first_t": ordered[0][0] if ordered else None,
        "last_t": ordered[-1][0] if ordered else None,
    }


class StreamDownloader:
    def __init__(
        self,
        mpd_url: str,
        output_path: str | Path,
        options: RecordOptions | None = None,
        log_context: str | None = None,
        on_preview: Callable[[bytes], None] | None = None,
    ):
        """While `preview_wanted` is set, the next video segment written clears it and calls `on_preview(preview())`, in
        the recording's event loop thread; keep the callback quick (e.g. hand the bytes to another thread)."""
        self.mpd_url = mpd_url
        self.base_url = mpd_url.rsplit("/", 1)[0] + "/"
        self.output_path = Path(output_path)
        self.segments_dir = self.output_path.with_name(self.output_path.stem + "_segments")
        self.options = options or RecordOptions()
        self.log_context = log_context
        self.on_preview = on_preview
        self.preview_wanted = False

        self.video_past_path = self.segments_dir / "video_past.tmp"
        self.audio_past_path = self.segments_dir / "audio_past.tmp"
        self.video_live_path = self.segments_dir / "video_live.tmp"
        self.audio_live_path = self.segments_dir / "audio_live.tmp"

        self.session: aiohttp.ClientSession | None = None
        self.stream_info: dict[str, Any] = {}
        self.live_download_queue: asyncio.Queue[int | None] = asyncio.Queue()
        self.stop_event = asyncio.Event()
        self.segment_results: dict[str, list[tuple[int, bool]]] = {"past": [], "live": []}
        self.bytes_written: dict[str, int] = {"past": 0, "live": 0}
        self.started_at = time.time()
        self.ended_at: float | None = None
        self.merge_result: dict[str, Any] = {}
        self.video_init: bytes | None = None
        self.latest_video: dict[str, bytes] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    async def run(self) -> dict[str, Any]:
        """Record until the stream ends or stop() is called, merge the output file and return summary()."""
        self._loop = asyncio.get_running_loop()
        token = log.RECORDING.set(self.log_context)
        try:
            await self._download()
        finally:
            self.ended_at = time.time()
            log.RECORDING.reset(token)
        return self.summary()

    def stop(self) -> None:
        """Stop downloading and merge what was recorded. Safe to call from any thread."""
        if self._loop is None:
            self.stop_event.set()
            return
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self.stop_event.set)

    def summary(self) -> dict[str, Any]:
        """Representations, per-track segments (with missing ranges) and bytes, and the merge result."""
        return {
            "version": 1,
            "output": self.output_path.name,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "representations": {
                kind: self.stream_info.get(kind, {}).get("attributes", {}) for kind in ("video", "audio")
            },
            "tracks": [
                _track_summary(name, self.segment_results[name], self.bytes_written[name]) for name in ("past", "live")
            ],
            "merge": self.merge_result,
        }

    def preview(self) -> bytes | None:
        """The video init segment followed by the latest video segment, a small decodable MP4."""
        segment = self.latest_video.get("live") or self.latest_video.get("past")
        if self.video_init and segment:
            return self.video_init + segment
        return None

    async def _download(self):
        self.segments_dir.mkdir(parents=True, exist_ok=True)
        log.MAIN.debug(f"Temporary files will be stored in: {self.segments_dir}")
        log.MAIN.debug(f"Final output file will be: {self.output_path}")

        connector = None
        if self.options.proxy:
            connector = proxy_connector(self.options.proxy)
            log.MAIN.debug(f"aiohttp proxy set: {redact_proxy_url(self.options.proxy)}")

        async with aiohttp.ClientSession(connector=connector) as session:
            self.session = session
            try:
                await self._fetch_initial_mpd()
                await self._download_init_segments()

                tasks = [
                    live.poll_live_manifest(self),
                    live.process_live_downloads(self),
                ]
                if not self.options.no_past:
                    tasks.append(past.download_past_segments(self))

                await asyncio.gather(*tasks)

            finally:
                log.MAIN.info("Download tasks finished. Proceeding to finalize video.")
                await merger.finalize_video(self)

    async def _fetch_initial_mpd(self):
        log.INIT.debug("Fetching initial MPD manifest...")
        root, _ = await mpd.fetch_and_parse_mpd(
            self.session, self.mpd_url, self.options.download_retries, self.options.download_retry_delay
        )
        if root is None:
            raise ManifestError("Could not fetch or parse initial manifest.")
        try:
            self.stream_info = mpd.parse_initial_stream_info(
                root, self.options.preferred_video_ids, self.options.preferred_audio_ids
            )
        except ValueError as e:
            raise ManifestError(f"Could not parse initial manifest: {e}") from e

        log.INIT.debug(f"Successfully parsed MPD. Current segment t={self.stream_info['initial_t']}.")

    async def _download_init_segments(self):
        log.INIT.info("Downloading initialization segments...")
        self.video_init, audio_init = await asyncio.gather(
            io.download_file(
                self, urljoin(self.base_url, self.stream_info["video"]["init"]), self.video_past_path, log.INIT
            ),
            io.download_file(
                self, urljoin(self.base_url, self.stream_info["audio"]["init"]), self.audio_past_path, log.INIT
            ),
        )
        if not (self.video_init and audio_init):
            raise InitSegmentError("Failed to download one or more initialization segments. Cannot proceed.")
