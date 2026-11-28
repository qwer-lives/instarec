import struct

import pytest

from instarec.utils import next_segment_time


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def sidx(version: int, earliest: int, durations: list[int]) -> bytes:
    times = struct.pack(">II" if version == 0 else ">QQ", earliest, 0)
    refs = b"".join(struct.pack(">III", 1000, d, 0x90000000) for d in durations)
    header = bytes([version, 0, 0, 0]) + struct.pack(">II", 1, 1000)
    return box(b"sidx", header + times + struct.pack(">HH", 0, len(durations)) + refs)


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
