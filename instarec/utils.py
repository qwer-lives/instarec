import asyncio
import contextlib
import struct
import subprocess
from pathlib import Path
from time import gmtime, strftime

from . import log


def format_bandwidth(bw: str) -> str:
    try:
        b = int(bw)
        if b > 1_000_000:
            return f"{b / 1_000_000:.2f} Mbps"
        return f"{b / 1_000:.1f} kbps"
    except (ValueError, TypeError):
        return "N/A"


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 0:
        return "[Invalid]"
    if seconds >= 86400:
        days = seconds // 86400
        return f"{days} day(s) {strftime('%H:%M:%S', gmtime(seconds % 86400))}"
    return strftime("%H:%M:%S", gmtime(seconds))


async def run_process(command: list[str]) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
    return stdout


def next_segment_time(segment: bytes) -> int | None:
    """The `$Time$` of the segment after a DASH media segment: its `sidx` earliest presentation time plus duration.

    Segments are named by presentation time, which `tfdt` (decode time) doesn't match when frames are reordered.
    """
    try:
        pos = 0
        while pos + 8 <= len(segment):
            size, kind = struct.unpack_from(">I4s", segment, pos)
            if kind == b"sidx":
                if segment[pos + 8] == 0:
                    (earliest,) = struct.unpack_from(">I", segment, pos + 20)
                    count_at = pos + 30
                else:
                    (earliest,) = struct.unpack_from(">Q", segment, pos + 20)
                    count_at = pos + 38
                (count,) = struct.unpack_from(">H", segment, count_at)
                return earliest + sum(struct.unpack_from(">I", segment, count_at + 6 + 12 * i)[0] for i in range(count))
            if kind == b"moof" or size < 8:
                return None
            pos += size
    except struct.error:
        return None
    return None


def get_video_duration(file_path: Path, ffprobe_path: str) -> float | None:
    if not file_path.exists() or file_path.stat().st_size == 0:
        return None
    try:
        command = [
            ffprobe_path,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(file_path),
        ]
        result = subprocess.run(command, check=True, capture_output=True, text=True)  # noqa: S603
        return float(result.stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        log.FFPROBE.exception(f"ffprobe failed to get duration for {file_path.name}.")
        return None
