import asyncio
import os
import sys

import pytest
from fake_cdn import box, sidx

from instarec.utils import (
    missing_times_line,
    next_segment_time,
    run_process,
    segment_start,
    segments_line,
    with_container,
)


@pytest.mark.parametrize("version", [0, 1])
def test_next_segment_time_from_sidx(version):
    segment = box(b"styp", b"msdhmsix") + sidx(version, 1834395, [1066]) + box(b"moof", b"") + box(b"mdat", b"x")
    assert next_segment_time(segment) == 1835461


def test_next_segment_time_sums_subsegments():
    assert next_segment_time(sidx(0, 100, [30, 40])) == 170


def test_next_segment_time_without_sidx():
    assert next_segment_time(box(b"styp", b"msdh") + box(b"moof", b"") + box(b"mdat", b"x")) is None
    assert next_segment_time(b"") is None
    assert next_segment_time(sidx(1, 5, [1])[:20]) is None


def test_segment_start_in_seconds():
    assert segment_start(sidx(0, 4885, [1066])) == 4.885
    assert segment_start(b"") is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [("out", "out.mkv"), ("john.doe", "john.doe.mkv"), ("a/2026.12.26", "a/2026.12.26.mkv"), ("out.MP4", "out.MP4")],
)
def test_with_container(path, expected):
    assert with_container(path) == expected


def test_missing_segments_and_times():
    past = {"name": "past", "written": 9, "expected": 10, "first_t": 5000}
    live = {"name": "live", "written": 1, "expected": 3, "first_t": 90000}
    past |= {"missing_ranges": [[3, 3]], "missing_times": [[71000, 75300]]}
    live |= {"missing_ranges": [[1, 2]], "missing_times": [[95000, None]]}
    summary = {"tracks": [past, live]}
    assert segments_line(summary) == "past 9/10 (missing 3), live 1/3 (missing 1-2)"
    assert missing_times_line(summary) == "4.3s at 1:06, the end at 1:30"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_processes_do_not_get_the_terminals_ctrl_c(tmp_path):
    command = [sys.executable, "-c", "import os; print(os.getpgrp(), os.getcwd())"]
    stdout, _ = asyncio.run(run_process(command, tmp_path))
    group, directory = stdout.decode().split()
    assert int(group) != os.getpgrp()
    assert directory == str(tmp_path)
