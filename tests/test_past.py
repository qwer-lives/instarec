import asyncio
from types import SimpleNamespace

from instarec import RecordOptions, past


def fake_downloader(publish_frame_time: int) -> SimpleNamespace:
    return SimpleNamespace(
        base_url="https://cdn.example/live/",
        stream_info={"publish_frame_time": publish_frame_time, "initial_t": 6085, "video": {"media": "v-$Time$.m4v"}},
        options=RecordOptions(past_segment_delay=0),
        stop_event=asyncio.Event(),
        video_past_path=None,
        audio_past_path=None,
    )


def run_past(monkeypatch, publish_frame_time: int, existing: set[int]) -> tuple[list[int], list[int]]:
    downloads, searches = [], []

    async def check_url_exists(downloader, url, timestamp, semaphore):
        return timestamp if timestamp in existing else None

    async def search(downloader, start_t):
        searches.append(start_t)
        return min(t for t in existing if t >= start_t)

    async def download(downloader, timestamp, *args):
        downloads.append(timestamp)
        return b"segment"

    monkeypatch.setattr(past, "check_url_exists", check_url_exists)
    monkeypatch.setattr(past, "search_forwards_for_next_segment", search)
    monkeypatch.setattr(past.io, "download_and_append_segment", download)
    monkeypatch.setattr(past, "next_segment_time", lambda segment: 6085)
    asyncio.run(past.download_past_segments(fake_downloader(publish_frame_time)))
    return downloads, searches


def test_past_starts_at_publish_frame_time(monkeypatch):
    assert run_past(monkeypatch, 4966, {4966}) == ([4966], [])


def test_past_searches_when_publish_frame_time_has_no_segment(monkeypatch):
    assert run_past(monkeypatch, 5000, {5018}) == ([5018], [5001])
