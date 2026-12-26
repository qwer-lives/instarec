import asyncio
from pathlib import Path
from typing import ClassVar

import pytest

from instarec import ManifestError, RecordOptions, cli, log, watch
from instarec.instagram import Broadcast, NetworkError, UserInfo, credentials


def broadcast(broadcast_id: str, username: str = "alice", title: str | None = "hi") -> Broadcast:
    return Broadcast(
        broadcast_id, "42", username, "Alice", title, 1795892968, 382, 679, f"https://x/{broadcast_id}.mpd", None, {}
    )


class FakeDownloader:
    instances: ClassVar[list["FakeDownloader"]] = []
    errors: ClassVar[list[Exception]] = []
    running = 0
    max_running = 0

    def __init__(self, mpd_url, output_path, options=None, log_context=None):
        self.output_path = output_path
        self.log_context = log_context
        self.stopped = asyncio.Event()
        self.merged = False
        self.error = FakeDownloader.errors.pop(0) if FakeDownloader.errors else None
        FakeDownloader.instances.append(self)

    async def run(self):
        if self.error:
            raise self.error
        FakeDownloader.running += 1
        FakeDownloader.max_running = max(FakeDownloader.max_running, FakeDownloader.running)
        log.LIVE_DL.info(f"downloading {self.output_path.name}")
        await self.stopped.wait()
        self.merged = True
        FakeDownloader.running -= 1
        return {
            "tracks": [
                {"name": "live", "written": 3, "expected": 3, "missing_ranges": [], "missing_times": [], "first_t": 0}
            ]
        }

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
    assert sorted(d.log_context for d in FakeDownloader.instances) == ["alice", "bob"]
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
def test_no_live_check_reaches_the_watcher(monkeypatch, tmp_path, argv, expected):
    received = []

    class FakeWatcher:
        def __init__(self, session, on_live, **options):
            received.append(options["check_live_on_start"])

        async def __aenter__(self):
            raise asyncio.CancelledError

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr(watch, "LiveWatcher", FakeWatcher)
    monkeypatch.setattr(credentials, "CONFIG_DIR", tmp_path)
    (tmp_path / "credentials.json").write_text('{"username": "user", "password": "password"}')
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cli.watch_main(cli.parse_args(["watch", "--any", *argv])))
    assert received == [expected]


@pytest.mark.parametrize("title", ["\U0001f600" * 80, "\u3042" * 80])
def test_long_titles_fit_in_a_file_name(tmp_path, title):
    path = watch.output_path("{title}_{username}_{broadcast_id}", broadcast("7", title=title))
    assert path.suffix == ".mkv"
    watch._claim_output(tmp_path / path)


def test_existing_recordings_are_not_overwritten(tmp_path):
    path = tmp_path / "alice" / "live.mkv"
    assert watch._claim_output(path) == path
    assert watch._claim_output(path).name == "live_2.mkv"
    path.with_name("live_3.mkv").touch()
    assert watch._claim_output(path).name == "live_4.mkv"


def test_a_recording_that_cannot_start_is_retried(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "START_RETRY_DELAYS", (0.01, 0.01))

    async def scenario():
        recs = recordings(monkeypatch, tmp_path)
        FakeDownloader.errors = [ManifestError("404")] * 4
        await recs.on_live(broadcast("1"))
        await asyncio.sleep(0.1)
        given_up = len(FakeDownloader.instances)
        await recs.on_live(broadcast("1"))
        await asyncio.sleep(0.1)
        active = list(recs.active)
        recs.stop()
        await recs.wait()
        return given_up, active

    assert asyncio.run(scenario()) == (3, ["1"])


def test_two_lives_of_one_account_keep_separate_logs(monkeypatch, tmp_path):
    async def scenario():
        recs = recordings(monkeypatch, tmp_path, log_dir=tmp_path / "logs")
        await recs.on_live(broadcast("1"))
        await recs.on_live(broadcast("2"))
        await asyncio.sleep(0.05)
        recs.stop()
        await recs.wait()

    log.LOGGER.setLevel("INFO")
    asyncio.run(scenario())
    logs = [path.read_text() for path in sorted((tmp_path / "logs").iterdir())]
    assert len(logs) == 2
    assert all(text.count("Recording broadcast") == 1 for text in logs)


def test_recording_goes_on_without_a_log_file(monkeypatch, tmp_path):
    (tmp_path / "logs").write_text("a file, not a directory")

    async def scenario():
        recs = recordings(monkeypatch, tmp_path, log_dir=tmp_path / "logs")
        await recs.on_live(broadcast("1"))
        await asyncio.sleep(0.05)
        active = list(recs.active)
        recs.stop()
        await recs.wait()
        return active

    assert asyncio.run(scenario()) == ["1"]


def test_failed_lookups_are_retried(monkeypatch, tmp_path):
    answers = [NetworkError("no route"), UserInfo("42", "alice")]

    async def resolve_user(name, proxy=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(watch, "resolve_user", resolve_user)
    for name in ("LOOKUP_DELAY_SECONDS", "LOOKUP_RETRY_SECONDS", "TARGETS_FILE_CHECK_SECONDS"):
        monkeypatch.setattr(watch, name, 0.01)

    async def scenario():
        targets = watch.Targets(["alice"], None, tmp_path / "ids.json")
        await targets.load()
        first = (dict(targets.user_ids), targets.unresolved)
        update = asyncio.create_task(targets.keep_updated())
        await asyncio.sleep(0.2)
        update.cancel()
        return first, (targets.user_ids, targets.unresolved)

    assert asyncio.run(scenario()) == (({}, True), ({"42": "alice"}, False))


def test_an_unreadable_targets_file_keeps_the_targets(tmp_path):
    targets_file = tmp_path / "targets.txt"
    targets_file.write_text("100\n")

    async def scenario():
        targets = watch.Targets([], targets_file, tmp_path / "ids.json")
        await targets.load()
        targets_file.write_bytes(b"101\n# caf\xe9\n")
        await targets.load()
        unreadable = dict(targets.user_ids)
        targets_file.unlink()
        await targets.load()
        return unreadable, targets.user_ids

    assert asyncio.run(scenario()) == ({"100": "100"}, {"100": "100"})


def test_a_renamed_target_is_reported(tmp_path, caplog):
    targets = watch.Targets([], None, tmp_path / "ids.json")
    targets.user_ids = {"42": "@Alice"}
    targets.check_username(broadcast("1", username="alice"))
    assert not caplog.records
    targets.check_username(broadcast("1", username="alice_new"))
    assert "is now called alice_new" in caplog.text


def test_watch_ends_when_the_listener_dies(monkeypatch, tmp_path):
    class DeadWatcher:
        def __init__(self, *args, **options):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def wait(self):
            pass

    monkeypatch.setattr(watch, "LiveWatcher", DeadWatcher)

    async def scenario():
        recs = recordings(monkeypatch, tmp_path)
        await recs.on_live(broadcast("1"))
        await asyncio.wait_for(watch.watch(None, None, recs, asyncio.Event()), 2)

    asyncio.run(scenario())
    assert all(d.merged for d in FakeDownloader.instances)


def test_a_failed_setup_names_the_broadcast_and_can_be_announced_again(monkeypatch, tmp_path, caplog):
    (tmp_path / "alice").write_text("a file, not a directory")

    async def scenario():
        recs = recordings(monkeypatch, tmp_path)
        recs.template = str(tmp_path / "{username}" / "{broadcast_id}.mkv")
        await recs.on_live(broadcast("1"))
        await recs.wait()
        (tmp_path / "alice").unlink()
        await recs.on_live(broadcast("1"))
        await asyncio.sleep(0.05)
        active = list(recs.active)
        await recs.on_live(broadcast("1"))
        recs.stop()
        await recs.wait()
        return active

    with caplog.at_level("INFO"):
        assert asyncio.run(scenario()) == ["1"]
    assert "Recording broadcast 1 failed unexpectedly" in caplog.text
    assert "Broadcast 1 was already seen" in caplog.text


def test_an_output_folder_on_a_missing_drive_is_an_error(tmp_path):
    (tmp_path / "drive").symlink_to(tmp_path / "not-mounted")
    with pytest.raises(FileExistsError):
        watch._claim_output(tmp_path / "drive" / "a.mkv")


def test_a_failed_reload_does_not_end_the_reloads(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "TARGETS_FILE_CHECK_SECONDS", 0.01)
    targets_file = tmp_path / "targets.txt"
    targets_file.write_text("100\n")

    async def scenario():
        targets = watch.Targets([], targets_file, tmp_path / "ids.json")
        read_file, targets._read_file = targets._read_file, lambda: 1 / 0
        update = asyncio.create_task(targets.keep_updated())
        await asyncio.sleep(0.05)
        targets._read_file = read_file
        await asyncio.sleep(0.1)
        update.cancel()
        return targets.user_ids

    assert asyncio.run(scenario()) == {"100": "100"}


def test_slots_are_unlimited_by_default(monkeypatch, tmp_path):
    recs = recordings(monkeypatch, tmp_path, max_concurrent=1)
    assert recs._slots._value == 1
    assert not recordings(monkeypatch, tmp_path)._slots.locked()


def test_announced_lives_are_checked_for_a_new_username(monkeypatch, tmp_path, caplog):
    class AnnouncingWatcher:
        def __init__(self, session, on_live, **options):
            self.on_live = on_live

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def wait(self):
            await self.on_live(broadcast("1", username="alice_new"))
            await asyncio.sleep(0.05)

    monkeypatch.setattr(watch, "LiveWatcher", AnnouncingWatcher)

    async def scenario():
        targets = watch.Targets([], None, tmp_path / "ids.json")
        targets.user_ids = {broadcast("1").user_id: "alice"}
        recs = recordings(monkeypatch, tmp_path)
        await asyncio.wait_for(watch.watch(None, targets, recs, asyncio.Event()), 2)

    asyncio.run(scenario())
    assert "Target alice" in caplog.text
    assert "is now called alice_new" in caplog.text
    assert [d.merged for d in FakeDownloader.instances] == [True]
