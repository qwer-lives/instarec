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
        self.requests.append("request")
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
        self.connect_timeout = self.fbns.transport.timeout
        self.fbns.connected = True

    def fbns_on(self, event, handler):
        self.fbns = SimpleNamespace(connected=False, transport=SimpleNamespace(timeout=None, sock=None))
        self.on_push = handler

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
    assert session.requests == ["request"]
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
        (ConnectionError("reset"), 4, "check"),
        (ConnectionError("reset"), 6, "token"),
        (ConnectionError("reset"), 8, "check"),
        (ConnectionError("connect failed: 5"), 1, "token"),
        (LoginRequired("expired"), 1, "login"),
        (RuntimeError("private_request failed: login_required"), 1, "login"),
    ],
)
def test_recovery_ladder(error, failures, expected):
    session = FakeSession({})
    live_watcher, _ = make_watcher(session)
    token_resets = []

    async def clear_push_auth():
        token_resets.append(True)

    live_watcher._clear_push_auth = clear_push_auth
    recovered = asyncio.run(live_watcher._recover(error, failures))
    assert recovered == (expected is not None)
    assert bool(token_resets) == (expected == "token")
    assert bool(session.invalidated) == (expected == "login")
    assert bool(session.requests) == (expected == "check")


def test_pushes_during_the_registration_are_handled():
    class PushingClient(FakeClient):
        async def fbns_connect(self):
            await super().fbns_connect()
            self.on_push(LIVE_PUSH)

    async def scenario():
        live_watcher, received = make_watcher(FakeSession(INFO), check_live_on_start=False)
        await live_watcher._connect(PushingClient())
        await asyncio.gather(*live_watcher._tasks)
        await live_watcher.stop()
        return received

    assert [b.broadcast_id for b in asyncio.run(scenario())] == ["123"]


def test_stopping_closes_a_connection_being_made():
    class HangingClient(FakeClient):
        closed = False

        async def fbns_connect(self):
            await asyncio.sleep(30)

        async def fbns_disconnect(self):
            self.closed = True

    async def scenario():
        session = FakeSession()
        session.client = client = HangingClient()
        session.get_client = lambda: asyncio.sleep(0, client)
        live_watcher, _ = make_watcher(session)
        live_watcher.start()
        await asyncio.sleep(0.05)
        await live_watcher.stop()
        return client

    assert asyncio.run(scenario()).closed


def test_a_failing_recovery_does_not_end_the_listener(monkeypatch):
    monkeypatch.setattr(watcher, "FBNS_ERROR_RETRY_SECONDS", 0)

    async def scenario():
        session = FakeSession()
        session.get_client = lambda: asyncio.sleep(0, FakeClient())
        live_watcher, _ = make_watcher(session)
        failures = []

        async def connect(client):
            raise ConnectionError("reset")

        async def recover(error, count):
            failures.append(count)
            raise OSError("disk full")

        live_watcher._connect, live_watcher._recover = connect, recover
        live_watcher.start()
        await asyncio.sleep(0.05)
        await live_watcher.stop()
        return failures

    assert asyncio.run(scenario())[:3] == [1, 2, 3]


def test_failing_state_callback_is_contained():
    def on_state(state):
        raise RuntimeError("boom")

    live_watcher, _ = make_watcher(FakeSession())
    live_watcher._on_state = on_state
    live_watcher._set_state(watcher.WatcherState.LISTENING)
    assert live_watcher.state is watcher.WatcherState.LISTENING


def test_connecting_times_out_sooner_than_listening():
    async def scenario():
        live_watcher, _ = make_watcher(FakeSession(), check_live_on_start=False)
        client = FakeClient()
        await live_watcher._connect(client)
        timeouts = client.connect_timeout, client.fbns.transport.timeout
        await live_watcher.stop()
        return timeouts

    assert asyncio.run(scenario()) == (10, 75)


def test_reconnecting_waits_at_most_five_minutes(monkeypatch):
    delays = []
    sleep = asyncio.sleep

    async def fake_sleep(delay):
        delays.append(delay)
        await sleep(0)

    async def scenario():
        session = FakeSession({})
        session.get_client = lambda: sleep(0, FakeClient())
        live_watcher, _ = make_watcher(session)

        async def connect(client):
            if len(delays) == 8:
                await sleep(30)
            raise ConnectionError("reset")

        live_watcher._connect = connect
        live_watcher.start()
        await sleep(0.05)
        await live_watcher.stop()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    asyncio.run(scenario())
    assert delays == [10, 20, 40, 80, 160, 300, 300, 300]


@pytest.mark.parametrize("connected", [True, False])
def test_a_closed_connection_is_an_error(connected):
    class Client:
        fbns = SimpleNamespace(connected=connected)

        async def fbns_read_once(self):
            return None

    read = watcher.LiveWatcher._read_once(Client())
    if connected:
        asyncio.run(read)
    else:
        with pytest.raises(ConnectionError):
            asyncio.run(read)
