import asyncio
import xml.etree.ElementTree as ET

import pytest

from instarec import interactive, mpd

TEMPLATE = (
    '<SegmentTemplate initialization="i" media="m-$Time$">'
    '<SegmentTimeline><S t="x1"/><S/><S t="5000"/></SegmentTimeline></SegmentTemplate>'
)


def manifest(**templates):
    representations = "".join(
        f'<Representation id="{kind}" mimeType="{kind}/mp4" bandwidth="1">{template}</Representation>'
        for kind, template in templates.items()
    )
    return ET.fromstring(f'<MPD xmlns="{mpd.NS["mpd"]}">{representations}</MPD>')  # noqa: S314


def test_video_and_audio_use_their_own_preferred_ids():
    root = manifest(video=TEMPLATE, audio=TEMPLATE)
    for kind in ("video", "audio"):
        other = ET.fromstring(ET.tostring(root.find(f"*[@id='{kind}']")))  # noqa: S314
        other.set("id", f"{kind}2")
        root.append(other)
    info = mpd.parse_initial_stream_info(root, ["video2"], ["audio2"])
    assert [info[kind]["attributes"]["id"] for kind in ("video", "audio")] == ["video2", "audio2"]


def test_segments_with_an_invalid_time_are_skipped():
    root = manifest(video=TEMPLATE, audio=TEMPLATE)
    assert mpd.segment_timestamps(root) == [5000]
    assert mpd.parse_initial_stream_info(root, None, None)["initial_t"] == 5000


@pytest.mark.parametrize(
    ("templates", "message"),
    [
        ({"video": "", "audio": TEMPLATE}, "video representation 'video' has no segment template"),
        ({"video": TEMPLATE, "audio": ""}, "audio representation 'audio' has no segment template"),
        ({"video": TEMPLATE}, "No representations found for mimeType 'audio/mp4'"),
    ],
)
def test_unusable_manifests_say_what_is_missing(templates, message):
    with pytest.raises(ValueError, match=message):
        mpd.parse_initial_stream_info(manifest(**templates), None, None)


def test_the_prompt_stops_without_audio(monkeypatch):
    async def fetch(*args, **kwargs):
        return manifest(video=TEMPLATE), False

    monkeypatch.setattr(mpd, "fetch_and_parse_mpd", fetch)
    with pytest.raises(RuntimeError, match="No audio streams"):
        asyncio.run(interactive.interactive_stream_selection("https://cdn.example/1.mpd"))
