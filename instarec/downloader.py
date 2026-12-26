import asyncio
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp

from . import io, live, log, merger, mpd, past, utils
from .exceptions import InitSegmentError, ManifestError
from .options import RecordOptions
from .proxy import redact_proxy_url

STOP_GRACE_SECONDS = 5


def _latest_with_init(init: bytes | None, latest: dict[str, bytes]) -> bytes | None:
    segment = latest.get("live") or latest.get("past")
    return init + segment if init and segment else None


def _track_summary(name: str, results: list[tuple[int, bool]], bytes_written: int, end_t: int | None) -> dict:
    ordered = sorted(results)
    missing = [index for index, (_, ok) in enumerate(ordered) if not ok]
    ranges: list[list[int]] = []
    for index in missing:
        if ranges and ranges[-1][1] == index - 1:
            ranges[-1][1] = index
        else:
            ranges.append([index, index])
    starts = [timestamp for timestamp, _ in ordered] + [end_t]
    return {
        "name": name,
        "bytes": bytes_written,
        "expected": len(ordered),
        "written": len(ordered) - len(missing),
        "missing_ranges": ranges,
        "missing_times": [[starts[first], starts[last + 1]] for first, last in ranges],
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
        self.mpd_url = mpd_url
        self.output_path = Path(output_path)
        self.segments_dir = utils.segments_dir(self.output_path)
        self.options = options or RecordOptions()
        self.log_context = log_context
        self.on_preview = on_preview
        self.preview_wanted = False

        self.video_past_path = self.segments_dir / "video_past.tmp"
        self.audio_past_path = self.segments_dir / "audio_past.tmp"
        self.video_live_path = self.segments_dir / "video_live.tmp"
        self.audio_live_path = self.segments_dir / "audio_live.tmp"
        self.track_paths = {
            "past": (self.video_past_path, self.audio_past_path),
            "live": (self.video_live_path, self.audio_live_path),
        }

        self.session: aiohttp.ClientSession | None = None
        self.stream_info: dict[str, Any] = {}
        self.live_download_queue: asyncio.Queue[tuple[int, bool] | None] = asyncio.Queue()
        self.stop_event = asyncio.Event()
        self.segment_results: dict[str, list[tuple[int, bool]]] = {"past": [], "live": []}
        self.bytes_written: dict[str, int] = {"past": 0, "live": 0}
        self.video_offsets: dict[str, float] = {}
        self.started_at = time.time()
        self.ended_at: float | None = None
        self.merge_result: dict[str, Any] = {}
        self.video_init: bytes | None = None
        self.audio_init: bytes | None = None
        self.latest_video: dict[str, bytes] = {}
        self.latest_audio: dict[str, bytes] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._deadline: asyncio.Timeout | None = None

    async def run(self) -> dict[str, Any]:
        self._loop = asyncio.get_running_loop()
        token = log.RECORDING.set(self.log_context)
        try:
            await self._download()
        finally:
            self.ended_at = time.time()
            log.RECORDING.reset(token)
        return self.summary()

    def stop(self) -> None:
        if self._loop is None:
            self.stop_event.set()
            return
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._stop)

    def _stop(self) -> None:
        self.stop_event.set()
        if self._deadline and self._deadline.when() is None:
            self._deadline.reschedule(asyncio.get_running_loop().time() + STOP_GRACE_SECONDS)

    def summary(self) -> dict[str, Any]:
        return {
            "version": 1,
            "output": self.output_path.name,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "representations": {
                kind: self.stream_info.get(kind, {}).get("attributes", {}) for kind in ("video", "audio")
            },
            "tracks": [
                _track_summary(name, self.segment_results[name], self.bytes_written[name], end_t)
                for name, end_t in (("past", self.stream_info.get("initial_t")), ("live", None))
            ],
            "merge": self.merge_result,
        }

    def preview(self) -> bytes | None:
        return _latest_with_init(self.video_init, self.latest_video)

    def audio_preview(self) -> bytes | None:
        return _latest_with_init(self.audio_init, self.latest_audio)

    async def _download(self):
        await asyncio.to_thread(self._prepare_segments_dir)
        log.MAIN.debug(f"Temporary files will be stored in: {self.segments_dir}")
        log.MAIN.debug(f"Final output file will be: {self.output_path}")
        if self.options.proxy:
            log.MAIN.debug(f"aiohttp proxy set: {redact_proxy_url(self.options.proxy)}")

        try:
            async with io.client_session(self.options.proxy) as session, asyncio.timeout(None) as self._deadline:
                self.session = session
                await self._fetch_initial_mpd()
                await self._download_init_segments()

                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(live.poll_live_manifest(self))
                    tasks.create_task(live.process_live_downloads(self))
                    if not self.options.no_past:
                        tasks.create_task(past.download_past_segments(self))
        except TimeoutError:
            log.MAIN.warning(f"Downloads didn't finish within {STOP_GRACE_SECONDS}s of the stop. Dropping them.")
        except ExceptionGroup as e:
            raise e.exceptions[0] from None
        finally:
            self._deadline = None
            log.MAIN.info("Download tasks finished. Proceeding to finalize video.")
            await merger.finalize_video(self)

    def _prepare_segments_dir(self) -> None:
        self.segments_dir.mkdir(parents=True, exist_ok=True)
        for path in (*self.track_paths["past"], *self.track_paths["live"]):
            if path.exists():
                log.MAIN.warning(f"Deleting {path}, left by an earlier recording.")
                path.unlink()

    async def _fetch_initial_mpd(self):
        log.INIT.debug("Fetching initial MPD manifest...")
        root, _ = await mpd.fetch_and_parse_mpd(
            self.session,
            self.mpd_url,
            self.options.download_retries,
            self.options.download_retry_delay,
            not_found_retries=self.options.download_retries,  # a live that just started may not have it yet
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
        self.video_init, self.audio_init = await asyncio.gather(
            io.download_file(
                self, urljoin(self.mpd_url, self.stream_info["video"]["init"]), self.video_past_path, log.INIT
            ),
            io.download_file(
                self, urljoin(self.mpd_url, self.stream_info["audio"]["init"]), self.audio_past_path, log.INIT
            ),
        )
        if not (self.video_init and self.audio_init):
            raise InitSegmentError("Failed to download one or more initialization segments. Cannot proceed.")
