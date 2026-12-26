import asyncio
from types import SimpleNamespace

import pytest

from instarec import RecordOptions, past


def fake_downloader(publish_frame_time: int) -> SimpleNamespace:
    return SimpleNamespace(
        mpd_url="https://cdn.example/live/1.mpd",
        stream_info={"publish_frame_time": publish_frame_time, "initial_t": 6085, "video": {"media": "v-$Time$.m4v"}},
        options=RecordOptions(past_segment_delay=0),
        stop_event=asyncio.Event(),
        track_paths={"past": (None, None)},
    )


def run_past(monkeypatch, publish_frame_time: int, existing: set[int]) -> tuple[list[int], list[int]]:
    downloads, searches = [], []

    async def check_url_exists(downloader, url, timestamp, semaphore):
        return timestamp if timestamp in existing else None

    async def search(downloader, start_t, end_t):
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
    assert run_past(monkeypatch, 5000, {5018}) == ([5018], [5000])


@pytest.mark.parametrize(("threshold", "expected"), [({}, 45000), ({"end_stream_miss_threshold": 30000}, None)])
def test_the_search_crosses_a_long_pause(monkeypatch, threshold, expected):
    async def check(downloader, url, timestamp, semaphore):
        return timestamp if timestamp == 45000 else None

    monkeypatch.setattr(past, "check_url_exists", check)
    downloader = SimpleNamespace(
        options=RecordOptions(**threshold),
        stop_event=asyncio.Event(),
        mpd_url="https://cdn.example/live/1.mpd",
        stream_info={"video": {"media": "v-$Time$"}},
    )
    assert asyncio.run(past.search_forwards_for_next_segment(downloader, 5001, 100000)) == expected
