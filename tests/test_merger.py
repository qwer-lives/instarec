import asyncio

import pytest

from instarec import RecordOptions, StreamDownloader, merger


@pytest.mark.parametrize("read_error", [True, False])
def test_segments_stay_when_ffmpeg_could_not_read_them_to_the_end(tmp_path, read_error):
    ffmpeg = tmp_path / "ffmpeg"
    message = "[in#0/concat @ 0x55] Error during demuxing: Input/output error" if read_error else ""
    ffmpeg.write_text(f'#!/bin/sh\necho "{message}" >&2\necho total_size=5\nexit 0\n')
    ffmpeg.chmod(0o755)
    downloader = StreamDownloader(
        "https://cdn.example/live/1.mpd", tmp_path / "out.mkv", RecordOptions(ffmpeg_path=str(ffmpeg))
    )
    downloader.segments_dir.mkdir()
    downloader.video_live_path.write_bytes(b"video")
    downloader.audio_live_path.write_bytes(b"audio")
    downloader.bytes_written["live"] = 10

    asyncio.run(merger.finalize_video(downloader))
    assert downloader.segments_dir.exists() is read_error
    assert (downloader.merge_result.get("exit_code") == 0) is not read_error
