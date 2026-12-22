import asyncio
from pathlib import Path
from typing import ClassVar

import pytest

from instarec import RecordOptions, cli, log, watch
from instarec.instagram import Broadcast, Credentials, UserInfo


def broadcast(broadcast_id: str, username: str = "alice", title: str | None = "hi") -> Broadcast:
    return Broadcast(
        broadcast_id, "42", username, "Alice", title, 1795892968, 382, 679, f"https://x/{broadcast_id}.mpd", None, {}
    )


class FakeDownloader:
    instances: ClassVar[list["FakeDownloader"]] = []
    running = 0
    max_running = 0

    def __init__(self, mpd_url, output_path, options=None, log_context=None):
        self.output_path = output_path
        self.log_context = log_context
        self.stopped = asyncio.Event()
        self.merged = False
        FakeDownloader.instances.append(self)

    async def run(self):
        FakeDownloader.running += 1
        FakeDownloader.max_running = max(FakeDownloader.max_running, FakeDownloader.running)
        log.LIVE_DL.info(f"downloading {self.output_path.name}")
        await self.stopped.wait()
        self.merged = True
        FakeDownloader.running -= 1
        return {"tracks": [{"name": "live", "written": 3, "expected": 3, "missing_ranges": []}]}

    def stop(self):
        self.stopped.set()


def recordings(monkeypatch, tmp_path, **kwargs) -> watch.Recordings:
    FakeDownloader.instances, FakeDownloader.running, FakeDownloader.max_running = [], 0, 0
    monkeypatch.setattr(watch, "StreamDownloader", FakeDownloader)
    return watch.Recordings(RecordOptions(), str(tmp_path / "{username}_{broadcast_id}_{title}.mkv"), **kwargs)


def test_output_path_fills_and_sanitises():
    path = watch.output_path("{username}/{date:%Y}_{title}", broadcast("7", title='Live: "Q&A" / part 1?'))
    assert path == Path("alice/2026_Live_ _Q&A_ _ part 1_.mkv")


def test_two_broadcasts_a_duplicate_and_a_graceful_stop(monkeypatch, tmp_path):
    async def scenario():
        recs = recordings(monkeypatch, tmp_path)
        await recs.on_live(broadcast("1"))
        await recs.on_live(broadcast("2", username="bob"))
        await recs.on_live(broadcast("1"))
        await asyncio.sleep(0.05)
        assert sorted(recs.active) == ["1", "2"]
        recs.stop()
        await recs.wait()
        await recs.on_live(broadcast("3"))
        return recs

    recs = asyncio.run(scenario())
    assert [d.log_context for d in FakeDownloader.instances] == ["alice", "bob"]
    assert all(d.merged for d in FakeDownloader.instances)
    assert recs.active == {}


def test_concurrency_cap(monkeypatch, tmp_path):
    async def scenario():
        recs = recordings(monkeypatch, tmp_path, max_concurrent=1)
        await recs.on_live(broadcast("1"))
        await recs.on_live(broadcast("2"))
        await asyncio.sleep(0.05)
        assert list(recs.active) == ["1"]
        FakeDownloader.instances[0].stop()
        await asyncio.sleep(0.05)
        assert list(recs.active) == ["2"]
        recs.stop()
        await recs.wait()

    asyncio.run(scenario())
    assert FakeDownloader.max_running == 1


def test_log_dir_gets_one_file_per_recording(monkeypatch, tmp_path):
    async def scenario():
        recs = recordings(monkeypatch, tmp_path, log_dir=tmp_path / "logs")
        await recs.on_live(broadcast("1"))
        await recs.on_live(broadcast("2", username="bob"))
        await asyncio.sleep(0.05)
        recs.stop()
        await recs.wait()

    log.LOGGER.setLevel("INFO")
    asyncio.run(scenario())
    alice = (tmp_path / "logs" / "alice_1_hi.log").read_text()
    assert "downloading alice_1_hi.mkv" in alice
    assert "Segments recorded: live 3/3." in alice
    assert "bob" not in alice


def test_targets_resolve_once_and_reload(monkeypatch, tmp_path):
    lookups = []

    async def resolve_user(name, proxy=None):
        lookups.append(name)
        return UserInfo({"alice": "42", "bob": "43"}[name], name)

    monkeypatch.setattr(watch, "resolve_user", resolve_user)
    monkeypatch.setattr(watch, "LOOKUP_DELAY_SECONDS", 0)
    targets_file = tmp_path / "targets.txt"
    targets_file.write_text("alice  # the first one\n\n")

    async def scenario():
        targets = watch.Targets(["@Alice", "100"], targets_file, tmp_path / "ids.json")
        await targets.load()
        first = dict(targets.user_ids)
        targets_file.write_text("alice\nbob\n")
        await targets.load()
        return first, targets

    first, targets = asyncio.run(scenario())
    assert first == {"42": "alice", "100": "100"}
    assert targets.user_ids == {"42": "alice", "100": "100", "43": "bob"}
    assert lookups == ["alice", "bob"]
    assert targets.accepts("43")
    assert not targets.accepts("44")


@pytest.mark.parametrize(("argv", "expected"), [([], True), (["--no-live-check"], False)])
def test_no_live_check_reaches_the_watcher(monkeypatch, argv, expected):
    received = []

    class FakeWatcher:
        def __init__(self, session, on_live, **options):
            received.append(options["check_live_on_start"])

        async def __aenter__(self):
            raise asyncio.CancelledError

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr(watch, "LiveWatcher", FakeWatcher)
    monkeypatch.setattr(cli.instagram, "load_credentials", lambda *args: Credentials("user", "password", "seed"))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cli.watch_main(cli.parse_args(["watch", "--any", *argv])))
    assert received == [expected]
