import asyncio
import contextlib
import struct
import subprocess


def format_bandwidth(bw: str) -> str:
    try:
        b = int(bw)
        if b > 1_000_000:
            return f"{b / 1_000_000:.2f} Mbps"
        return f"{b / 1_000:.1f} kbps"
    except (ValueError, TypeError):
        return "N/A"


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


def segments_line(summary: dict) -> str:
    """`past 3/4 (missing 1), live 19/19`: written/expected segments per track and the missing indexes (`a-b`)."""
    parts = []
    for track in summary["tracks"]:
        missing = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in track["missing_ranges"])
        counts = f"{track['name']} {track['written']}/{track['expected']}"
        parts.append(f"{counts} (missing {missing})" if missing else counts)
    return ", ".join(parts)
