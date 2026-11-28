"""Record every live of some accounts (or every live push the account gets) as it starts: `instarec watch`."""

import asyncio
import contextlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from . import log
from .downloader import StreamDownloader
from .exceptions import RecordingError
from .instagram import Broadcast, InstagramError, InstagramSession, LiveWatcher, resolve_user
from .instagram.lookup import normalize_identifier
from .options import RecordOptions
from .utils import segments_line

DEFAULT_TEMPLATE = "{username}/{date:%Y%m%d_%H%M%S}_{username}_{broadcast_id}.mkv"
TARGETS_FILE_CHECK_SECONDS = 10
LOOKUP_DELAY_SECONDS = 1
_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


def _safe(value: str, limit: int = 80) -> str:
    """A string usable as (part of) a file name on any OS."""
    return _UNSAFE.sub("_", value).strip(" .")[:limit].strip(" .") or "_"


def output_path(template: str, broadcast: Broadcast) -> Path:
    """Fill the output template (`{username} {user_id} {full_name} {broadcast_id} {title} {date:%…}`) for a broadcast.

    `{date}` is when the live started. Values are made safe for file names; the template's own `/` make directories.
    """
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
    return Path(path if Path(template).suffix else f"{path}.mkv")


def check_template(template: str) -> None:
    """Raise ValueError if the template can't be filled."""
    example = Broadcast("1", "1", "user", "User", "Title", None, None, None, "https://example.com/1.mpd", None, {})
    try:
        output_path(template, example)
    except (KeyError, IndexError, ValueError) as e:
        raise ValueError(f"Invalid output template {template!r}: {e!r}") from e


async def wait_for_live(session: InstagramSession, user_id: str) -> Broadcast:
    """Wait for the next live push of one user and return its broadcast."""
    found: asyncio.Future[Broadcast] = asyncio.get_running_loop().create_future()

    async def on_live(broadcast: Broadcast) -> None:
        if not found.done():
            found.set_result(broadcast)

    async with LiveWatcher(session, on_live, accept_user=lambda uid: uid == user_id):
        return await found


class Targets:
    """The user IDs to record, from names on the command line and an optional file (one per line, `#` comments).

    Usernames are resolved once through the web profile page and cached in `cache_path`; numeric IDs need no lookup.
    """

    def __init__(self, names: list[str], file: Path | None, cache_path: Path, proxy: str | None = None):
        self.names = list(names)
        self.file = file
        self.cache_path = cache_path
        self.proxy = proxy
        self.user_ids: dict[str, str] = {}
        self._cache: dict[str, str] | None = None
        self._file_mtime: float | None = None

    def accepts(self, user_id: str) -> bool:
        return user_id in self.user_ids

    async def load(self) -> None:
        if self._cache is None:
            self._cache = await asyncio.to_thread(self._read_cache)
        names = list(self.names)
        if self.file:
            self._file_mtime, file_names = await asyncio.to_thread(self._read_file)
            names += file_names
        resolved = {}
        for name in names:
            if user_id := await self._user_id(name):
                resolved[user_id] = name
        self.user_ids = resolved
        listed = ", ".join(f"{name} ({user_id})" for user_id, name in resolved.items()) or "none"
        log.WATCH.info(f"Watching {len(resolved)} target(s): {listed}.")

    async def reload_on_change(self) -> None:
        """Re-read the targets file whenever it changes (a local mtime check every few seconds)."""
        while True:
            await asyncio.sleep(TARGETS_FILE_CHECK_SECONDS)
            mtime = await asyncio.to_thread(self._mtime)
            if mtime != self._file_mtime:
                log.WATCH.info(f"{self.file} changed, reloading targets.")
                await self.load()

    async def _user_id(self, name: str) -> str | None:
        clean = normalize_identifier(name).lower()
        if clean.isdigit():
            return clean
        if clean in self._cache:
            return self._cache[clean]
        try:
            user = await resolve_user(clean, proxy=self.proxy)
        except InstagramError as e:
            log.WATCH.error(f"Skipping target {name}: {e}")
            return None
        finally:
            await asyncio.sleep(LOOKUP_DELAY_SECONDS)
        self._cache[clean] = user.user_id
        await asyncio.to_thread(self._write_cache)
        return user.user_id

    def _mtime(self) -> float | None:
        return self.file.stat().st_mtime if self.file.exists() else None

    def _read_file(self) -> tuple[float | None, list[str]]:
        if not self.file.exists():
            log.WATCH.warning(f"Targets file {self.file} doesn't exist (yet).")
            return None, []
        lines = self.file.read_text(encoding="utf-8").splitlines()
        return self._mtime(), [line.split("#", 1)[0].strip() for line in lines if line.split("#", 1)[0].strip()]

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


class _RecordingFilter(logging.Filter):
    def __init__(self, recording: str):
        super().__init__()
        self.recording = recording

    def filter(self, record: logging.LogRecord) -> bool:
        return getattr(record, "recording", None) == self.recording


class Recordings:
    """One StreamDownloader task per broadcast, deduplicated by broadcast ID, at most `max_concurrent` at a time.

    Recordings run as their own tasks, so stopping the watcher doesn't cancel them: `stop()` stops them gracefully
    (they merge) and `wait()` waits for every merge.
    """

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
        self._tasks: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(max_concurrent) if max_concurrent else contextlib.nullcontext()
        self._stopping = False

    async def on_live(self, broadcast: Broadcast) -> None:
        if self._stopping:
            return
        if broadcast.broadcast_id in self._seen:
            log.WATCH.info(f"Broadcast {broadcast.broadcast_id} is already being recorded.")
            return
        self._seen.add(broadcast.broadcast_id)
        task = asyncio.create_task(self._record(broadcast))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def stop(self) -> None:
        self._stopping = True
        for downloader in self.active.values():
            downloader.stop()

    async def wait(self) -> None:
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _record(self, broadcast: Broadcast) -> None:
        name = broadcast.username or broadcast.user_id
        log.RECORDING.set(name)
        output = output_path(self.template, broadcast)
        if isinstance(self._slots, asyncio.Semaphore) and self._slots.locked():
            log.WATCH.info(f"Broadcast {broadcast.broadcast_id} waits for a free slot (--max-concurrent).")
        async with self._slots:
            if self._stopping:
                return
            downloader = StreamDownloader(broadcast.mpd_url, output, self.options, log_context=name)
            self.active[broadcast.broadcast_id] = downloader
            handler = await asyncio.to_thread(self._log_handler, name, output)
            log.WATCH.info(f"Recording broadcast {broadcast.broadcast_id} to {output} (title: {broadcast.title!r})")
            try:
                summary = await downloader.run()
                log.SUMMARY.info(f"Segments recorded: {segments_line(summary)}.")
            except RecordingError as e:
                log.WATCH.error(f"Could not record broadcast {broadcast.broadcast_id}: {e}")
            finally:
                del self.active[broadcast.broadcast_id]
                if handler:
                    log.LOGGER.removeHandler(handler)
                    handler.close()

    def _log_handler(self, name: str, output: Path) -> logging.Handler | None:
        if not self.log_dir:
            return None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(self.log_dir / f"{output.stem}.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter(log.FORMAT))
        handler.addFilter(_RecordingFilter(name))
        log.LOGGER.addHandler(handler)
        return handler


async def watch(
    session: InstagramSession, targets: Targets | None, recordings: Recordings, stop_event: asyncio.Event
) -> None:
    """Record lives until `stop_event` is set (`targets=None` accepts every live push), then merge every recording."""
    reload = asyncio.create_task(targets.reload_on_change()) if targets and targets.file else None
    try:
        async with LiveWatcher(session, recordings.on_live, accept_user=targets.accepts if targets else None):
            await stop_event.wait()
    finally:
        if reload:
            reload.cancel()
    recordings.stop()
    if recordings.active:
        log.WATCH.info(f"Stopping and merging {len(recordings.active)} recording(s)...")
    await recordings.wait()
