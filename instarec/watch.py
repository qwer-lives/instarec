import asyncio
import contextlib
import json
import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from . import log
from .downloader import StreamDownloader
from .exceptions import RecordingError
from .instagram import (
    Broadcast,
    InstagramError,
    InstagramSession,
    LiveWatcher,
    UserNotFoundError,
    resolve_user,
)
from .instagram.lookup import normalize_identifier
from .options import RecordOptions
from .utils import log_segments, segments_dir, with_container

DEFAULT_TEMPLATE = "{username}/{date:%Y%m%d_%H%M%S}_{username}_{broadcast_id}.mkv"
TARGETS_FILE_CHECK_SECONDS = 10
LOOKUP_DELAY_SECONDS = 1
LOOKUP_RETRY_SECONDS = 300
START_RETRY_DELAYS = (10, 30, 60)
_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


def _safe(value: str, limit: int = 100) -> str:
    # In bytes, like the 255 that file systems allow for a name
    cut = _UNSAFE.sub("_", value).strip(" .").encode()[:limit].decode(errors="ignore")
    return cut.strip(" .") or "_"


def output_path(template: str, broadcast: Broadcast) -> Path:
    started = datetime.fromtimestamp(broadcast.published_time) if broadcast.published_time else datetime.now()
    username = broadcast.username or broadcast.user_id
    path = template.format(
        username=_safe(username),
        user_id=broadcast.user_id,
        full_name=_safe(broadcast.full_name or username),
        broadcast_id=broadcast.broadcast_id,
        title=_safe(broadcast.title or ""),
        date=started,
    )
    return Path(with_container(path))


def _claim_output(path: Path) -> Path:
    """`path`, numbered if it or its segments directory exists, reserved by creating the segments directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    output, number = path, 1
    while True:
        if not output.exists():
            with contextlib.suppress(FileExistsError):
                segments_dir(output).mkdir()
                return output
        number += 1
        output = path.with_stem(f"{path.stem}_{number}")


def check_template(template: str) -> None:
    example = Broadcast("1", "1", "user", "User", "Title", None, None, None, "https://example.com/1.mpd", None, {})
    try:
        output_path(template, example)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as e:
        raise ValueError(f"Invalid output template {template!r}: {e!r}") from e


class Targets:
    def __init__(self, names: list[str], file: Path | None, cache_path: Path, proxy: str | None = None):
        self.names = list(names)
        self.file = file
        self.cache_path = cache_path
        self.proxy = proxy
        self.user_ids: dict[str, str] = {}
        self.unresolved = False
        self._file_names: list[str] = []
        self._loaded_at = 0.0
        self._cache: dict[str, str] | None = None
        self._file_mtime: float | None = None

    def accepts(self, user_id: str) -> bool:
        return user_id in self.user_ids

    async def load(self) -> None:
        if self._cache is None:
            self._cache = await asyncio.to_thread(self._read_cache)
        if self.file:
            await asyncio.to_thread(self._read_file)
        self.unresolved = False
        resolved = {}
        for name in self.names + self._file_names:
            if user_id := await self._user_id(name):
                resolved[user_id] = name
        self.user_ids = resolved
        self._loaded_at = time.monotonic()
        listed = ", ".join(f"{name} ({user_id})" for user_id, name in resolved.items()) or "none"
        log.WATCH.info(f"Watching {len(resolved)} target(s): {listed}.")

    async def keep_updated(self) -> None:
        while True:
            await asyncio.sleep(TARGETS_FILE_CHECK_SECONDS)
            try:
                if self.file and await asyncio.to_thread(self._mtime) != self._file_mtime:
                    log.WATCH.info(f"{self.file} changed, reloading targets.")
                    await self.load()
                elif self.unresolved and time.monotonic() - self._loaded_at >= LOOKUP_RETRY_SECONDS:
                    log.WATCH.info("Looking up the missing targets again.")
                    await self.load()
            except Exception:
                log.WATCH.exception("Could not reload the targets.")

    def check_username(self, broadcast: Broadcast) -> None:
        name = normalize_identifier(self.user_ids.get(broadcast.user_id, "")).lower()
        if name and not name.isdigit() and broadcast.username and broadcast.username.lower() != name:
            log.WATCH.warning(
                f"Target {name} (user {broadcast.user_id}) is now called {broadcast.username}. "
                f"If {name} belongs to someone else now, remove it from {self.cache_path}."
            )

    async def _user_id(self, name: str) -> str | None:
        clean = normalize_identifier(name).lower()
        if clean.isdigit():
            return clean
        if clean in self._cache:
            return self._cache[clean]
        try:
            user = await resolve_user(clean, proxy=self.proxy)
        except UserNotFoundError as e:
            log.WATCH.error(f"Skipping target {name}: {e}")
            return None
        except InstagramError as e:
            log.WATCH.error(f"Could not look up target {name}, trying again in {LOOKUP_RETRY_SECONDS}s: {e}")
            self.unresolved = True
            return None
        finally:
            await asyncio.sleep(LOOKUP_DELAY_SECONDS)
        self._cache[clean] = user.user_id
        await asyncio.to_thread(self._write_cache)
        return user.user_id

    def _mtime(self) -> float | None:
        return self.file.stat().st_mtime if self.file.exists() else None

    def _read_file(self) -> None:
        self._file_mtime = self._mtime()  # before reading, so that a change in between is noticed
        try:
            lines = self.file.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            log.WATCH.warning(f"Targets file {self.file} doesn't exist (yet).")
        except (OSError, UnicodeDecodeError) as e:
            log.WATCH.error(f"Could not read the targets file {self.file}: {e}")
        else:
            self._file_names = [name for line in lines if (name := line.split("#", 1)[0].strip())]

    def _read_cache(self) -> dict[str, str]:
        try:
            return json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, indent=1, sort_keys=True), encoding="utf-8")
        except OSError as e:
            log.WATCH.warning(f"Could not save the user ID cache {self.cache_path}: {e}")


class Recordings:
    def __init__(
        self,
        options: RecordOptions,
        template: str = DEFAULT_TEMPLATE,
        max_concurrent: int | None = None,
        log_dir: Path | None = None,
    ):
        self.options = options
        self.template = template
        self.log_dir = log_dir
        self.active: dict[str, StreamDownloader] = {}
        self._seen: set[str] = set()
        self._names: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(max_concurrent or sys.maxsize)
        self._stopping = asyncio.Event()

    async def on_live(self, broadcast: Broadcast) -> None:
        if self._stopping.is_set():
            return
        if broadcast.broadcast_id in self._seen:
            log.WATCH.info(f"Broadcast {broadcast.broadcast_id} was already seen. Ignoring it.")
            return
        self._seen.add(broadcast.broadcast_id)
        task = asyncio.create_task(self._record(broadcast))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def stop(self) -> None:
        self._stopping.set()
        for downloader in self.active.values():
            downloader.stop()

    async def wait(self) -> None:
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _record(self, broadcast: Broadcast) -> None:
        name = broadcast.username or broadcast.user_id
        if name in self._names:
            name = f"{name} {broadcast.broadcast_id}"
        self._names.add(name)
        log.RECORDING.set(name)
        if self._slots.locked():
            log.WATCH.info(f"Broadcast {broadcast.broadcast_id} waits for a free slot (--max-concurrent).")
        try:
            async with self._slots:
                await self._record_with_retries(broadcast, name)
        except Exception:
            log.WATCH.exception(f"Recording broadcast {broadcast.broadcast_id} failed unexpectedly.")
            self._seen.discard(broadcast.broadcast_id)
        finally:
            self._names.discard(name)

    async def _record_with_retries(self, broadcast: Broadcast, name: str) -> None:
        for delay in (*START_RETRY_DELAYS, None):
            if self._stopping.is_set():
                return
            try:
                await self._run_downloader(broadcast, name)
                return
            except RecordingError as e:
                retrying = f"Trying again in {delay}s." if delay else "Giving up until it is announced again."
                log.WATCH.error(f"Could not record broadcast {broadcast.broadcast_id}: {e} {retrying}")
            if delay:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), delay)
        self._seen.discard(broadcast.broadcast_id)

    async def _run_downloader(self, broadcast: Broadcast, name: str) -> None:
        output = await asyncio.to_thread(_claim_output, output_path(self.template, broadcast))
        handler = await asyncio.to_thread(self._log_handler, name, output)
        downloader = StreamDownloader(broadcast.mpd_url, output, self.options, log_context=name)
        self.active[broadcast.broadcast_id] = downloader
        if self._stopping.is_set():
            downloader.stop()
        log.WATCH.info(f"Recording broadcast {broadcast.broadcast_id} to {output} (title: {broadcast.title!r})")
        try:
            log_segments(await downloader.run())
        finally:
            del self.active[broadcast.broadcast_id]
            if handler:
                log.remove_recording_handler(handler)

    def _log_handler(self, name: str, output: Path) -> logging.Handler | None:
        if not self.log_dir:
            return None
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            return log.add_recording_handler(self.log_dir / f"{output.stem}.log", name)
        except OSError as e:
            log.WATCH.error(f"Could not open a log file in {self.log_dir}: {e}")
            return None


async def watch(
    session: InstagramSession,
    targets: Targets | None,
    recordings: Recordings,
    stop_event: asyncio.Event,
    check_live_on_start: bool = True,
) -> None:
    async def on_live(broadcast: Broadcast) -> None:
        if targets:
            targets.check_username(broadcast)
        await recordings.on_live(broadcast)

    update = asyncio.create_task(targets.keep_updated()) if targets else None
    stop = asyncio.create_task(stop_event.wait())
    try:
        async with LiveWatcher(
            session,
            on_live,
            accept_user=targets.accepts if targets else None,
            check_live_on_start=check_live_on_start,
        ) as watcher:
            listener = asyncio.create_task(watcher.wait())
            await asyncio.wait([stop, listener], return_when=asyncio.FIRST_COMPLETED)
            listener.cancel()
    finally:
        stop.cancel()
        if update:
            update.cancel()
    recordings.stop()
    if recordings.active:
        log.WATCH.info(f"Stopping and merging {len(recordings.active)} recording(s)...")
    await recordings.wait()
