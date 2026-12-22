import asyncio
from types import SimpleNamespace

import pytest
from aiograpi.exceptions import LoginRequired

from instarec.instagram import Broadcast, LiveWatcher, watcher

INFO = {
    "id": "123",
    "broadcast_owner": {"pk": 42, "username": "alice", "full_name": "Alice"},
    "broadcast_message": "hi",
    "published_time": "1795892968",
    "dimensions": {"height": 679, "width": 382},
    "dash_abr_playback_url": "https://example.com/live.mpd",
}
TRAY = {
    "broadcasts": [
        INFO,
        {**INFO, "id": "124", "broadcast_owner": {"pk": 43, "username": "bob"}},
        {"id": "125", "broadcast_owner": {"pk": 42}, "broadcast_status": "active"},
    ]
}
LIVE_PUSH = {"collapse_key": "live_broadcast", "ig": "broadcast?id=123&reel_id=42"}


class FakeSession:
    def __init__(self, *responses):
        self.client = None
        self.responses = list(responses)
        self.requests = []
        self.invalidated = 0

    async def private_request(self, endpoint, **kwargs):
        self.requests.append(endpoint)
        return self.responses.pop(0)

    async def request(self, call):
        self.requests.append("reels_tray")
        return self.responses.pop(0)

    async def save(self):
        pass

    async def invalidate(self, client=None):
        self.invalidated += 1


def make_watcher(session, **options):
    received = []

    async def on_live(broadcast):
        received.append(broadcast)

    return LiveWatcher(session, on_live, **options), received


def test_broadcast_from_info():
    broadcast = Broadcast.from_info(INFO, "0")
    assert (broadcast.broadcast_id, broadcast.user_id, broadcast.username) == ("123", "42", "alice")
    assert broadcast.title == "hi"
    assert (broadcast.published_time, broadcast.width, broadcast.height) == (1795892968, 382, 679)
    assert broadcast.mpd_url == INFO["dash_abr_playback_url"]
    assert broadcast.raw is INFO


class FakeClient:
    fbns = None

    async def fbns_connect(self):
        self.fbns = SimpleNamespace(connected=True, transport=SimpleNamespace(timeout=None, sock=None))

    def fbns_on(self, event, handler):
        pass

    async def fbns_disconnect(self):
        self.fbns = None


def test_lives_in_progress_are_checked_on_the_first_connection_only():
    async def scenario():
        session = FakeSession(TRAY)
        live_watcher, received = make_watcher(session, accept_user=lambda user_id: user_id == "42")
        client = FakeClient()
        await live_watcher._connect(client)
        await live_watcher._connect(client)  # a reconnect
        while live_watcher._tasks:
            await asyncio.gather(*live_watcher._tasks)
        await live_watcher.stop()
        return session, received

    session, received = asyncio.run(scenario())
    assert session.requests == ["reels_tray"]
    assert [b.broadcast_id for b in received] == ["123"]


def test_check_live_on_start_can_be_disabled():
    async def scenario():
        session = FakeSession(TRAY)
        live_watcher, _ = make_watcher(session, check_live_on_start=False)
        await live_watcher._connect(FakeClient())
        while live_watcher._tasks:
            await asyncio.gather(*live_watcher._tasks)
        await live_watcher.stop()
        return session

    assert asyncio.run(scenario()).requests == []


def test_non_live_push_is_ignored():
    live_watcher, _ = make_watcher(FakeSession())
    live_watcher._on_push({"collapse_key": "comment", "ig": "media?id=1"})
    assert not live_watcher._tasks


def test_live_push_emits_broadcast():
    session = FakeSession(INFO)
    live_watcher, received = make_watcher(session)
    asyncio.run(live_watcher._handle_live_push(LIVE_PUSH))
    assert session.requests == ["live/123/info/"]
    assert [b.broadcast_id for b in received] == ["123"]


def test_rejected_user_makes_no_request():
    session = FakeSession()
    live_watcher, received = make_watcher(session, accept_user=lambda user_id: user_id != "42")
    asyncio.run(live_watcher._handle_live_push(LIVE_PUSH))
    assert session.requests == []
    assert received == []


def test_missing_mpd_is_retried_once(monkeypatch):
    monkeypatch.setattr(watcher, "BROADCAST_RETRY_DELAY_SECONDS", 0)
    session = FakeSession({"broadcast_status": "active"}, INFO)
    live_watcher, received = make_watcher(session)
    asyncio.run(live_watcher._handle_live_push(LIVE_PUSH))
    assert session.requests == ["live/123/info/", "live/123/info/"]
    assert len(received) == 1


@pytest.mark.parametrize(
    ("error", "failures", "expected"),
    [
        (ConnectionError("reset"), 1, None),
        (ConnectionError("reset"), 2, "token"),
        (ConnectionError("reset"), 3, None),
        (ConnectionError("reset"), 4, "login"),
        (ConnectionError("reset"), 6, "token"),
        (ConnectionError("reset"), 8, "login"),
        (ConnectionError("connect failed: 5"), 1, "token"),
        (LoginRequired("expired"), 1, "login"),
        (RuntimeError("private_request failed: login_required"), 1, "login"),
    ],
)
def test_recovery_ladder(error, failures, expected):
    session = FakeSession()
    live_watcher, _ = make_watcher(session)
    token_resets = []

    async def clear_push_auth():
        token_resets.append(True)

    live_watcher._clear_push_auth = clear_push_auth
    recovered = asyncio.run(live_watcher._recover(error, failures))
    assert recovered == (expected is not None)
    assert bool(token_resets) == (expected == "token")
    assert bool(session.invalidated) == (expected == "login")


def test_failing_state_callback_is_contained():
    def on_state(state):
        raise RuntimeError("boom")

    live_watcher, _ = make_watcher(FakeSession())
    live_watcher._on_state = on_state
    live_watcher._set_state(watcher.WatcherState.LISTENING)
    assert live_watcher.state is watcher.WatcherState.LISTENING
