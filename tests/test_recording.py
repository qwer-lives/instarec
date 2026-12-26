import asyncio
import contextlib

import aiohttp
import pytest
from fake_cdn import FakeCDN, make_downloader, recorded, stub_ffmpeg

from instarec import ManifestError, downloader, io, live, log, past

TIMES = list(range(5000, 17000, 1000))


def record(tmp_path, cdn, name="out.mkv", **options):
    async def scenario():
        async with cdn:
            recording = make_downloader(cdn, tmp_path / name, **options)
            return recording, await asyncio.wait_for(recording.run(), 20)

    return asyncio.run(scenario())


def test_past_and_live_are_merged_in_order(tmp_path):
    recording, summary = record(tmp_path, FakeCDN(TIMES, past=6))
    output = tmp_path / "out.mkv"
    assert recorded(output) == recorded(output, "a") == TIMES
    assert output.read_bytes().startswith(b"<v-init>")
    assert [(t["written"], t["missing_ranges"]) for t in summary["tracks"]] == [(5, []), (7, [])]
    assert summary["merge"] == {"exit_code": 0, "output_bytes": output.stat().st_size, "out_seconds": 1.5}
    assert not recording.segments_dir.exists()


def test_audio_keeps_its_lead_over_the_video(tmp_path):
    record(tmp_path, FakeCDN(TIMES, past=6))
    assert "-itsoffset 0.100 -i concat:video" in (tmp_path / "out.mkv.args").read_text()


def test_no_past_records_from_the_live_edge(tmp_path):
    record(tmp_path, FakeCDN(TIMES, past=6), no_past=True)
    assert recorded(tmp_path / "out.mkv") == TIMES[5:]


def test_a_pipe_in_the_output_path(tmp_path):
    record(tmp_path, FakeCDN(TIMES, past=6), name="a|b.mkv")
    assert recorded(tmp_path / "a|b.mkv") == TIMES


def test_leftover_segments_are_dropped_and_other_files_kept(tmp_path):
    directory = tmp_path / "out_segments"
    directory.mkdir()
    (directory / "video_live.tmp").write_bytes(b"<v1>")
    (directory / "notes.txt").write_text("mine")
    record(tmp_path, FakeCDN(TIMES, past=6))
    assert recorded(tmp_path / "out.mkv") == TIMES
    assert [path.name for path in directory.iterdir()] == ["notes.txt"]


def test_nothing_is_merged_without_segments(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404 if name[2:].isdigit() else None
    recording, summary = record(tmp_path, cdn, no_past=True)
    assert summary["merge"] == {}
    assert not (tmp_path / "out.mkv").exists()
    assert not recording.segments_dir.exists()


def test_the_first_manifest_is_retried_on_404(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404 if name == "1.mpd" and count < 4 else None
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == TIMES


def test_a_manifest_that_never_appears(tmp_path, caplog):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404
    with pytest.raises(ManifestError):
        record(tmp_path, cdn, download_retries=2)
    assert [path.name for path in tmp_path.iterdir()] == ["ffmpeg"]
    assert "FFmpeg" not in caplog.text
    assert "Segment not found" not in caplog.text


@pytest.mark.parametrize("status", [404, 410, 503])
def test_recording_ends_when_the_manifest_disappears(tmp_path, caplog, status):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: status if name == "1.mpd" and count > 4 else None
    record(tmp_path, cdn, live_end_timeout=0.3)
    assert recorded(tmp_path / "out.mkv") == TIMES[:9]
    assert ("Not found: http" in caplog.text) == (status == 404)


def test_malformed_and_empty_answers_are_survived(tmp_path):
    cdn = FakeCDN(TIMES, past=6)

    def answer(method, name, count):
        if name == "1.mpd" and count == 3:
            return cdn.manifest().replace('t="', 't="x', 1).encode()
        return b"" if name == "v-6000" and count == 1 else None

    cdn.answer = answer
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == TIMES


def test_a_long_past_gap_is_crossed_and_measured(tmp_path):
    times = [5000, 6000, 7000, 12500, 13500, 14500, 15500]
    _, summary = record(tmp_path, FakeCDN(times, past=6), search_chunk_size=3000)
    assert recorded(tmp_path / "out.mkv") == times
    past = summary["tracks"][0]
    assert (past["missing_ranges"], past["missing_times"]) == ([[3, 3]], [[8000, 12500]])


def test_a_missing_segment_needs_no_search(tmp_path):
    cdn = FakeCDN(TIMES, past=8)
    cdn.answer = lambda method, name, count: 404 if name in ("v-7000", "a-7000", "a-9000") else None
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == [t for t in TIMES if t not in (7000, 9000)]
    assert cdn.heads() == 2  # the first segment, and the guess after 7000


def test_the_search_finds_the_first_segment_even_if_it_answers_last(tmp_path):
    async def late():
        await asyncio.sleep(0.3)

    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: late() if (method, name) == ("HEAD", "v-5000") else None

    async def scenario():
        async with cdn:
            recording = make_downloader(cdn, tmp_path / "out.mkv", search_chunk_size=3000, max_search_requests=3000)
            async with io.client_session(None) as recording.session:
                await recording._fetch_initial_mpd()
                return await past.search_forwards_for_next_segment(recording, 4000, 10000)

    assert asyncio.run(scenario()) == 5000


def test_passing_errors_on_the_first_segment(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 503 if (method, name) == ("HEAD", "v-5000") and count < 3 else None
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == TIMES
    assert cdn.heads() == 3


def test_a_failing_task_stops_the_others_before_the_merge(tmp_path, monkeypatch):
    async def fail(recording):
        await asyncio.sleep(0.1)
        raise OSError("disk full")

    monkeypatch.setattr(live, "process_live_downloads", fail)

    async def scenario():
        async with FakeCDN(TIMES, past=11) as cdn:
            cdn.ends = False
            before = asyncio.all_tasks()
            with pytest.raises(OSError, match="disk full"):
                await make_downloader(cdn, tmp_path / "out.mkv", past_segment_delay=0.03).run()
            return {task.get_coro().__name__ for task in asyncio.all_tasks() - before}

    left = asyncio.run(scenario())
    assert not left & {"poll_live_manifest", "download_past_segments"}
    assert 0 < len(recorded(tmp_path / "out.mkv")) < 10


def test_stop_does_not_wait_for_a_hung_cdn(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "STOP_GRACE_SECONDS", 0.2)

    async def scenario():
        cdn = FakeCDN(TIMES, past=6)
        cdn.answer = lambda method, name, count: asyncio.sleep(30) if name == "v-12000" else None
        async with cdn:
            recording = make_downloader(cdn, tmp_path / "out.mkv")
            task = asyncio.create_task(recording.run())
            await asyncio.sleep(0.5)
            recording.stop()
            return await asyncio.wait_for(task, 3)

    assert asyncio.run(scenario())["merge"]["exit_code"] == 0
    assert recorded(tmp_path / "out.mkv") == [t for t in TIMES if t < 12000]


def test_stop_during_the_merge(tmp_path):
    ffmpeg = stub_ffmpeg(tmp_path, "#!/bin/sh\nsleep 0.5\n")
    errors = []

    async def scenario():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: errors.append(context))
        async with FakeCDN(TIMES, past=6) as cdn:
            recording = make_downloader(cdn, tmp_path / "out.mkv", ffmpeg_path=ffmpeg)
            task = asyncio.create_task(recording.run())
            await asyncio.sleep(0.4)
            recording.stop()
            return await asyncio.wait_for(task, 3)

    assert asyncio.run(scenario())["merge"]["exit_code"] == 0
    assert errors == []


def test_a_failed_merge_keeps_the_segments(tmp_path):
    ffmpeg = stub_ffmpeg(tmp_path, "#!/bin/sh\nexit 3\n")
    recording, summary = record(tmp_path, FakeCDN(TIMES, past=6), ffmpeg_path=ffmpeg)
    assert summary["merge"] == {"exit_code": 3}
    assert recording.video_live_path.exists()


def test_a_failed_poll_is_retried_by_the_next_one(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 503 if name == "1.mpd" and count in (3, 5) else None

    async def scenario():
        async with cdn:
            await asyncio.wait_for(make_downloader(cdn, tmp_path / "out.mkv", download_retry_delay=5).run(), 3)

    asyncio.run(scenario())
    assert recorded(tmp_path / "out.mkv") == TIMES


def manifest_outage(cdn, first, last):
    def answer(method, name, count):
        if name == "1.mpd" and first <= count <= last:
            cdn.published += 1  # the live goes on
            return 503
        return None

    return answer


@pytest.mark.parametrize(("first", "last"), [(4, 12), (2, 10)])
def test_live_segments_that_left_the_manifest_during_an_outage(tmp_path, first, last):
    times = list(range(5000, 30000, 1000))
    cdn = FakeCDN(times, past=6)
    cdn.answer = manifest_outage(cdn, first, last)
    _, summary = record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == recorded(tmp_path / "out.mkv", "a") == times
    assert summary["tracks"][1]["written"] == summary["tracks"][1]["expected"] == 20
    assert cdn.heads() == 1


def test_an_ended_live_lists_segments_recovered_before(tmp_path):
    times = list(range(5000, 22000, 1000))
    cdn = FakeCDN(times, past=6)
    outage = manifest_outage(cdn, 3, 9)

    def answer(method, name, count):
        if name == "1.mpd" and cdn.published == len(times):
            cdn.window = 10
        return outage(method, name, count)

    cdn.answer = answer
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == recorded(tmp_path / "out.mkv", "a") == times


def test_the_first_live_segment_needs_no_second_manifest(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 503 if name == "1.mpd" and count > 1 else None
    record(tmp_path, cdn, live_end_timeout=0.1)
    assert recorded(tmp_path / "out.mkv") == TIMES[:6]


@pytest.mark.parametrize("lost", [13000, 14000, 18000])
def test_a_segment_lost_during_an_outage_is_reported(tmp_path, lost):
    times = list(range(5000, 30000, 1000))
    cdn = FakeCDN(times, past=6)
    outage = manifest_outage(cdn, 4, 12)
    cdn.answer = lambda method, name, count: 404 if name in (f"v-{lost}", f"a-{lost}") else outage(method, name, count)
    _, summary = record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == [t for t in times if t != lost]
    assert summary["tracks"][1]["missing_times"] == [[lost, lost + 1000]]


def test_a_pause_of_the_live_is_not_searched(tmp_path):
    times = [*range(5000, 13000, 1000), *range(60000, 68000, 1000)]
    cdn = FakeCDN(times, past=6)
    _, summary = record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == times
    assert summary["tracks"][1]["missing_ranges"] == []
    assert cdn.heads() == 1


@pytest.mark.parametrize("missing", ["v-13000", "a-13000"])
def test_a_listed_segment_that_is_not_there_yet(tmp_path, missing):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404 if name == missing and count < 3 else None
    record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == recorded(tmp_path / "out.mkv", "a") == TIMES


def test_only_live_segments_are_retried_on_404(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404 if name in ("v-7000", "v-13000") else None
    _, summary = record(tmp_path, cdn)
    assert recorded(tmp_path / "out.mkv") == [t for t in TIMES if t not in (7000, 13000)]
    assert [track["missing_ranges"] for track in summary["tracks"]] == [[[2, 2]], [[3, 3]]]
    assert [cdn.requests.count(("GET", name)) for name in ("v-7000", "v-13000")] == [1, 3]


def test_the_cdn_sees_a_browser(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    record(tmp_path, cdn)
    assert cdn.user_agents == {io.USER_AGENT}


def test_only_silence_times_out(monkeypatch):
    assert io.TIMEOUT.sock_read < io.TIMEOUT.total
    monkeypatch.setattr(io, "TIMEOUT", aiohttp.ClientTimeout(total=5, sock_read=0.3))
    connections = []

    async def serve(reader, writer):
        connections.append(writer)
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\n")
        for _ in range(3 if len(connections) == 1 else 6):  # the first answer goes silent halfway
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.1)

    async def scenario():
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        async with io.client_session(None) as session:
            content, _ = await asyncio.wait_for(io.fetch_url_content(session, url, 2, 0, log.PAST), 3)
        for writer in connections:
            writer.close()
        server.close()
        return content

    assert asyncio.run(scenario()) == b"xxxxxx"
    assert len(connections) == 2


def test_a_proxy_that_is_down_for_a_moment(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    refused = []

    async def relay(reader, writer):
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()

    async def socks(reader, writer):
        if 5 <= len(refused) + accepted[0] < 9 and len(refused) < 4:
            refused.append(1)
            if len(refused) % 2:
                await reader.readexactly(3)  # closes cleanly instead of resetting the connection
            writer.close()
            return
        accepted[0] += 1
        await reader.readexactly(3)
        writer.write(b"\x05\x00")
        request = await reader.readexactly(10)
        upstream = await asyncio.open_connection("127.0.0.1", int.from_bytes(request[8:], "big"))
        writer.write(b"\x05\x00\x00\x01" + bytes(6))
        await asyncio.gather(relay(reader, upstream[1]), relay(upstream[0], writer))

    accepted = [0]

    async def scenario():
        async with cdn:
            cdn.close_connections = True  # so that every request goes through the proxy's handshake
            server = await asyncio.start_server(socks, "127.0.0.1", 0)
            proxy = f"socks5://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            recording = make_downloader(cdn, tmp_path / "out.mkv", proxy=proxy)
            await asyncio.wait_for(recording.run(), 20)
            server.close()

    asyncio.run(scenario())
    assert len(refused) == 4
    assert recorded(tmp_path / "out.mkv") == TIMES
