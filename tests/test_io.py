import asyncio
import resource
from typing import ClassVar

import pytest
from aiohttp_socks import ProxyConnectionError

from instarec import StreamDownloader, io, log


def test_on_preview_fires_once_each_time_it_is_wanted_with_the_matching_audio(monkeypatch, tmp_path):
    previews = []

    async def fetch(session, url, retries, retry_delay, log):
        return url.rsplit("/", 1)[1].encode(), None

    def on_preview(data):
        previews.append((data, downloader.audio_preview()))
        raise RuntimeError("a failing callback must not fail the recording")

    monkeypatch.setattr(io, "fetch_url_content", fetch)
    downloader = StreamDownloader("https://cdn.example/live/1.mpd", tmp_path / "out.mkv", on_preview=on_preview)
    downloader.stream_info = {"video": {"media": "v$Time$"}, "audio": {"media": "a$Time$"}}
    downloader.video_init = b"init|"
    downloader.audio_init = b"ainit|"
    tmp_path.joinpath("out_segments").mkdir()

    async def write(t):
        paths = (downloader.video_past_path, downloader.audio_past_path)
        assert await io.download_and_append_segment(downloader, t, "live", *paths, log.LIVE_DL) == f"v{t}".encode()

    async def scenario():
        await write(1)
        downloader.preview_wanted = True
        await write(2)
        await write(3)
        downloader.preview_wanted = True
        await write(4)

    asyncio.run(scenario())
    assert previews == [(b"init|v2", b"ainit|a2"), (b"init|v4", b"ainit|a4")]
    assert not downloader.preview_wanted


def test_a_failed_write_leaves_no_partial_segment(tmp_path):
    video_path, audio_path = tmp_path / "video_past.tmp", tmp_path / "audio_past.tmp"
    video_path.write_bytes(b"init")
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (100_000, limits[1]))
    try:
        with pytest.raises(OSError, match="File too large"):
            io._append_pair(video_path, bytes(200_000), audio_path, b"audio")
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert video_path.read_bytes() == b"init"


def test_proxy_errors_are_retried():
    class Response:
        status = 200
        headers: ClassVar[dict] = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read(self):
            return b"segment"

    class Session:
        calls = 0

        def get(self, url):
            self.calls += 1
            if self.calls < 3:
                raise ProxyConnectionError("refused")
            return Response()

    assert asyncio.run(io.fetch_url_content(Session(), "https://cdn.example/1", 3, 0, log.PAST))[0] == b"segment"


@pytest.mark.parametrize("query", ["", "?sig=a/b"])
def test_segment_urls_are_relative_to_the_manifest(tmp_path, query):
    downloader = StreamDownloader(f"https://cdn.example/live-dash/ID/1.mpd{query}", tmp_path / "out.mkv")
    downloader.stream_info = {"video": {"media": "../v/1-$Time$.m4v?ms=X"}}
    assert io.segment_url(downloader, "video", 5000) == "https://cdn.example/live-dash/v/1-5000.m4v?ms=X"
