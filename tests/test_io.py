import asyncio

from instarec import StreamDownloader, io, log


def test_on_preview_fires_once_each_time_it_is_wanted(monkeypatch, tmp_path):
    previews = []

    async def fetch(session, url, retries, retry_delay, log):
        return url.rsplit("/", 1)[1].encode(), None

    def on_preview(data):
        previews.append(data)
        raise RuntimeError("a failing callback must not fail the recording")

    monkeypatch.setattr(io, "fetch_url_content", fetch)
    downloader = StreamDownloader("https://cdn.example/live/1.mpd", tmp_path / "out.mkv", on_preview=on_preview)
    downloader.stream_info = {"video": {"media": "v$Time$"}, "audio": {"media": "a$Time$"}}
    downloader.video_init = b"init|"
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
    assert previews == [b"init|v2", b"init|v4"]
    assert not downloader.preview_wanted
