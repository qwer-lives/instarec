import asyncio
import contextlib
import logging
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import log

CONTAINERS = {".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".avi", ".flv"}


def format_bandwidth(bw: str) -> str:
    try:
        b = int(bw)
        if b > 1_000_000:
            return f"{b / 1_000_000:.2f} Mbps"
        return f"{b / 1_000:.1f} kbps"
    except (ValueError, TypeError):
        return "N/A"


def with_container(path: str) -> str:
    return path if Path(path).suffix.lower() in CONTAINERS else f"{path}.mkv"


def segments_dir(output_path: Path) -> Path:
    return output_path.with_name(f"{output_path.stem}_segments")


async def run_process(command: list[str], cwd: Path) -> tuple[bytes, bytes]:
    # Its own process group, so that a Ctrl+C in the terminal doesn't reach it
    group: dict[str, Any] = {"start_new_session": True}
    if sys.platform == "win32":
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **group
    )
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
    return stdout, stderr


def _segment_index(segment: bytes) -> tuple[int, int, int] | None:
    """The earliest presentation time, duration and timescale in a DASH media segment's `sidx`."""
    try:
        pos = 0
        while pos + 8 <= len(segment):
            size, kind = struct.unpack_from(">I4s", segment, pos)
            if kind == b"sidx":
                (timescale,) = struct.unpack_from(">I", segment, pos + 16)
                if segment[pos + 8] == 0:
                    (earliest,) = struct.unpack_from(">I", segment, pos + 20)
                    count_at = pos + 30
                else:
                    (earliest,) = struct.unpack_from(">Q", segment, pos + 20)
                    count_at = pos + 38
                (count,) = struct.unpack_from(">H", segment, count_at)
                duration = sum(struct.unpack_from(">I", segment, count_at + 6 + 12 * i)[0] for i in range(count))
                return earliest, duration, timescale
            if kind == b"moof" or size < 8:
                return None
            pos += size
    except struct.error:
        return None
    return None


def next_segment_time(segment: bytes) -> int | None:
    """The `$Time$` of the segment after a DASH media segment: its `sidx` earliest presentation time plus duration.

    Segments are named by presentation time, which `tfdt` (decode time) doesn't match when frames are reordered.
    """
    index = _segment_index(segment)
    return index[0] + index[1] if index else None


def segment_start(segment: bytes) -> float | None:
    index = _segment_index(segment)
    return index[0] / index[2] if index and index[2] else None


def segments_line(summary: dict) -> str:
    parts = []
    for track in summary["tracks"]:
        missing = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in track["missing_ranges"])
        counts = f"{track['name']} {track['written']}/{track['expected']}"
        parts.append(f"{counts} (missing {missing})" if missing else counts)
    return ", ".join(parts)


def missing_times_line(summary: dict) -> str:
    starts = [track["first_t"] for track in summary["tracks"] if track["first_t"] is not None]
    parts = []
    for start, end in (gap for track in summary["tracks"] for gap in track["missing_times"]):
        at = (start - min(starts)) // 1000
        length = f"{(end - start) / 1000:.1f}s" if end is not None else "the end"
        parts.append(f"{length} at {at // 60}:{at % 60:02}")
    return ", ".join(parts)


def log_segments(summary: dict) -> None:
    missing = missing_times_line(summary)
    log.SUMMARY.log(logging.WARNING if missing else logging.INFO, f"Segments recorded: {segments_line(summary)}.")
    if missing:
        log.SUMMARY.warning(f"Missing from the recording: {missing}.")
