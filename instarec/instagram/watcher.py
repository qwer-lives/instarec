import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import parse_qs, urlsplit

from aiograpi import Client
from aiograpi.realtime.mqttot import write_pingreq_packet

from .. import log
from ._throttle import ConnectionLogThrottler
from .exceptions import AuthError
from .session import InstagramSession, is_login_required

BROADCAST_RETRY_DELAY_SECONDS = 30
LOGIN_INITIAL_BACKOFF_SECONDS = 60
LOGIN_BACKOFF_MULTIPLIER = 3.0
LOGIN_MAX_BACKOFF_SECONDS = 3600
FBNS_ERROR_RETRY_SECONDS = 10
FBNS_MAX_BACKOFF_SECONDS = 1800
FBNS_AUTH_RESET_THRESHOLD = 2
FBNS_SESSION_INVALIDATE_THRESHOLD = 4
FBNS_PING_DELAY_SECONDS = 45
FBNS_SOCKET_TIMEOUT = 75
FBNS_STABLE_CONNECTION_SECONDS = 180
FBNS_AUTH_ERRORS = (
    "connect failed: 4",
    "connect failed: 5",
    "registration failed",
    "not authorized",
    "unauthorized",
    "invalid request",
)


class WatcherState(Enum):
    LOGGING_IN = "logging_in"
    LOGIN_FAILED = "login_failed"
    CONNECTING = "connecting"
    LISTENING = "listening"
    BACKING_OFF = "backing_off"


@dataclass(frozen=True)
class Broadcast:
    broadcast_id: str
    user_id: str
    username: str | None
    full_name: str | None
    title: str | None
    published_time: int | None
    width: int | None
    height: int | None
    """Display size from `dimensions`, not the stream's resolution (the MPD's representations have that)."""
    mpd_url: str
    cover_frame_url: str | None
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_info(cls, info: dict[str, Any], user_id: str) -> "Broadcast":
        """Build from a `live/{broadcast_id}/info/` response or a `feed/reels_tray/` `broadcasts` entry."""
        owner = info.get("broadcast_owner") or {}
        dimensions = info.get("dimensions") or {}
        published_time = info.get("published_time")
        return cls(
            broadcast_id=str(info.get("id")),
            user_id=str(owner.get("pk") or user_id),
            username=owner.get("username"),
            full_name=owner.get("full_name") or owner.get("username"),
            title=info.get("broadcast_message") or None,
            published_time=int(published_time) if published_time else None,
            width=dimensions.get("width"),
            height=dimensions.get("height"),
            mpd_url=info["dash_abr_playback_url"],
            cover_frame_url=info.get("cover_frame_url"),
            raw=info,
        )


class LiveWatcher:
    """Receives Instagram live notifications over FBNS push and hands each new broadcast to `on_live`.

    Once the push connection is first up, the lives already in progress are handed over too (one `feed/reels_tray/`
    request: every followed account that is live). Reconnects don't repeat it. A broadcast can reach `on_live` twice
    (from that check and a push), so deduplicate by `broadcast_id`.

    `accept_user(user_id)` filters broadcasts before they are looked up (None accepts every live push the account
    receives, and every followed account already live); `on_state` is called on every `WatcherState` change, with the
    reason in `error`.
    """

    def __init__(
        self,
        session: InstagramSession,
        on_live: Callable[[Broadcast], Awaitable[None]],
        accept_user: Callable[[str], bool] | None = None,
        on_state: Callable[[WatcherState], None] | None = None,
    ):
        self.session = session
        self.state: WatcherState | None = None
        self.error: str | None = None
        self._on_live = on_live
        self._accept_user = accept_user
        self._on_state = on_state
        self._client: Client | None = None
        self._task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._throttler = ConnectionLogThrottler()
        self._checked_live_now = False

    async def __aenter__(self):
        self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()
        return False

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())
            self._task.add_done_callback(self._on_run_done)

    @staticmethod
    def _on_run_done(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception():
            log.WATCH.error("The push notification listener stopped unexpectedly.", exc_info=task.exception())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self._disconnect()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def _set_state(self, state: WatcherState, error: str | None = None) -> None:
        self.error = error
        if state != self.state:
            self.state = state
            if self._on_state:
                try:
                    self._on_state(state)
                except Exception:
                    log.WATCH.exception(f"The watcher state callback failed for {state.name}.")

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self) -> None:
        log.WATCH.info("Starting the push notification listener.")
        backoff = LOGIN_INITIAL_BACKOFF_SECONDS
        failures = 0
        connected_at: float | None = None

        while True:
            if self.session.client is None:
                self._set_state(WatcherState.LOGGING_IN)
            try:
                client = await self.session.get_client()
            except AuthError as e:
                await self._disconnect()
                connected_at = None
                self._throttler.alert_active = True
                self._set_state(WatcherState.LOGIN_FAILED, self.session.last_error or str(e))
                log.WATCH.info(f"Login failed ({e}). Retrying in {int(backoff)}s.")
                await asyncio.sleep(backoff)
                backoff = min(LOGIN_MAX_BACKOFF_SECONDS, backoff * LOGIN_BACKOFF_MULTIPLIER)
                failures = 0
                continue

            backoff = LOGIN_INITIAL_BACKOFF_SECONDS
            try:
                if client is not self._client or not client.fbns or not client.fbns.connected:
                    connected_at = await self._connect(client)
                await self._read_once(client)
            except Exception as e:
                if connected_at is not None and time.monotonic() - connected_at >= FBNS_STABLE_CONNECTION_SECONDS:
                    failures = 0
                connected_at = None
                failures += 1
                await self._disconnect()
                alert = await self._recover(e, failures)
                retry_delay = min(FBNS_MAX_BACKOFF_SECONDS, int(FBNS_ERROR_RETRY_SECONDS * 2 ** min(failures - 1, 8)))
                self._set_state(WatcherState.BACKING_OFF, str(e))
                self._throttler.record_disconnect(str(e), retry_delay, alert)
                await asyncio.sleep(retry_delay)

    async def _connect(self, client: Client) -> float:
        self._set_state(WatcherState.CONNECTING)
        self._throttler.record_attempt()
        await self._disconnect()
        await client.fbns_connect()
        client.fbns.transport.timeout = FBNS_SOCKET_TIMEOUT
        if client.fbns.transport.sock:
            client.fbns.transport.sock.settimeout(FBNS_SOCKET_TIMEOUT)
        self._client = client
        await self.session.save()
        client.fbns_on("push", self._on_push)
        self._throttler.record_success()
        self._ping_task = asyncio.create_task(self._ping(client))
        self._set_state(WatcherState.LISTENING)
        if not self._checked_live_now:
            self._checked_live_now = True
            self._spawn(self._check_live_now())
        return time.monotonic()

    @staticmethod
    async def _read_once(client: Client) -> None:
        started = time.monotonic()
        packet = await client.fbns_read_once()
        if not client.fbns or not client.fbns.connected:
            raise ConnectionError("FBNS connection closed")
        if packet is None and time.monotonic() - started >= FBNS_SOCKET_TIMEOUT - 5:
            raise TimeoutError("FBNS read timed out without response")

    async def _ping(self, client: Client) -> None:
        while True:
            await asyncio.sleep(FBNS_PING_DELAY_SECONDS)
            if not client.fbns or not client.fbns.connected:
                return
            try:
                await client.fbns._send(write_pingreq_packet())
            except Exception as e:
                log.WATCH.warning(f"Failed to send a push connection ping: {e}")
                with contextlib.suppress(Exception):
                    await client.fbns_disconnect()
                return

    async def _disconnect(self) -> None:
        if self._ping_task is not None:
            self._ping_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ping_task
            self._ping_task = None
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.fbns_disconnect()
            self._client = None

    async def _recover(self, error: Exception, failures: int) -> bool:
        """Log in again or re-register the push token when the failure calls for it; True if either happened."""
        if is_login_required(error):
            log.WATCH.warning(f"Session expired ({error}). Logging in again.")
            await self.session.invalidate()
        elif failures % FBNS_SESSION_INVALIDATE_THRESHOLD == 0:
            log.WATCH.warning(f"{failures} consecutive push connection failures ({error}). Logging in again.")
            await self.session.invalidate()
        elif (
            any(marker in str(error).lower() for marker in FBNS_AUTH_ERRORS)
            or failures % FBNS_SESSION_INVALIDATE_THRESHOLD == FBNS_AUTH_RESET_THRESHOLD
        ):
            log.WATCH.warning(f"Push registration error ({error}). Resetting the push token and registering again.")
            await self._clear_push_auth()
        else:
            return False
        return True

    async def _clear_push_auth(self) -> None:
        client = self.session.client
        if client is not None:
            client.fbns = None
            client.settings.pop("fbns_auth", None)
            await self.session.save()

    def _on_push(self, payload: dict[str, Any]) -> None:
        kind = f"{payload.get('collapse_key', '')} {payload.get('c', '')}".lower()
        if "live_broadcast" in kind:
            self._spawn(self._handle_live_push(payload))

    async def _handle_live_push(self, payload: dict[str, Any]) -> None:
        params = parse_qs(urlsplit(payload.get("ig", "")).query)
        broadcast_id = params.get("id", [None])[0]
        user_id = params.get("reel_id", [None])[0] or payload.get("s")
        if not broadcast_id or not user_id:
            log.WATCH.warning("Could not parse the broadcast of a live push notification.")
            return
        user_id = str(user_id)
        if self._accept_user and not self._accept_user(user_id):
            log.WATCH.debug(f"Ignoring live push notification from user {user_id}.")
            return

        log.WATCH.info(f"Live push notification: broadcast {broadcast_id} from user {user_id}.")
        info = await self._find_broadcast(broadcast_id)
        if info is None:
            log.WATCH.info(f"Broadcast {broadcast_id} not ready. Checking again in {BROADCAST_RETRY_DELAY_SECONDS}s.")
            await asyncio.sleep(BROADCAST_RETRY_DELAY_SECONDS)
            info = await self._find_broadcast(broadcast_id)
        if info is None:
            log.WATCH.warning(f"Could not find the MPD of broadcast {broadcast_id}.")
            return

        await self._emit(info, user_id)

    async def _check_live_now(self) -> None:
        try:
            tray = await self.session.request(lambda client: client.get_reels_tray_feed())
        except Exception as e:
            log.WATCH.warning(f"Could not check who is live right now: {e}")
            return
        broadcasts = [info for info in tray.get("broadcasts") or [] if info.get("dash_abr_playback_url")]
        log.WATCH.info(f"{len(broadcasts)} followed account(s) live right now.")
        for info in broadcasts:
            user_id = str((info.get("broadcast_owner") or {}).get("pk", ""))
            if self._accept_user and not self._accept_user(user_id):
                continue
            log.WATCH.info(f"Already live: broadcast {info.get('id')} from user {user_id}.")
            self._spawn(self._emit(info, user_id))

    async def _emit(self, info: dict[str, Any], user_id: str) -> None:
        try:
            await self._on_live(Broadcast.from_info(info, user_id))
        except Exception:
            log.WATCH.exception(f"The live broadcast callback failed for broadcast {info.get('id')}.")

    async def _find_broadcast(self, broadcast_id: str) -> dict[str, Any] | None:
        try:
            info = await self.session.private_request(f"live/{broadcast_id}/info/")
        except Exception as e:
            log.WATCH.warning(f"Live info request for broadcast {broadcast_id} failed: {e}")
            return None
        if info.get("dash_abr_playback_url"):
            return info
        log.WATCH.debug(f"Broadcast {broadcast_id} has no MPD yet (status: {info.get('broadcast_status')}).")
        return None
