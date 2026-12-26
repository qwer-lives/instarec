import asyncio
import contextlib
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from . import log, utils

if TYPE_CHECKING:
    from .downloader import StreamDownloader

READ_ERROR = b"Error during demuxing: "  # ffmpeg still exits with 0 when it could not read an input to its end


def _parse_progress(output: str) -> dict[str, int | float]:
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    parsed: dict[str, int | float] = {}
    if values.get("total_size", "N/A").isdigit():
        parsed["output_bytes"] = int(values["total_size"])
    if values.get("out_time_us", "N/A").isdigit():
        parsed["out_seconds"] = int(values["out_time_us"]) / 1_000_000
    return parsed


def _concat_input(*parts: Path) -> str:
    return "concat:" + "|".join(part.name for part in parts if part.exists())


def _executable(path: str) -> str:
    # Absolute, because ffmpeg runs in the segments directory
    return str(Path(shutil.which(path) or path).absolute())


def _remove_segments(downloader: "StreamDownloader") -> None:
    for path in (*downloader.track_paths["past"], *downloader.track_paths["live"]):
        path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        downloader.segments_dir.rmdir()


async def finalize_video(downloader: "StreamDownloader"):
    log.MERGE.debug("Starting final merge process...")

    if not any(downloader.bytes_written.values()):
        log.MERGE.warning("No segments were recorded, so there is nothing to merge.")
        await asyncio.to_thread(_remove_segments, downloader)
        return

    try:
        # Audio segments start ~0.1s before their video, which ffmpeg drops by moving each input to 0
        video_offset = next((offset for t in ("past", "live") if (offset := downloader.video_offsets.get(t))), 0)
        ffmpeg_command = [
            _executable(downloader.options.ffmpeg_path),
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-itsoffset",
            f"{video_offset:.3f}",
            "-i",
            _concat_input(downloader.video_past_path, downloader.video_live_path),
            "-i",
            _concat_input(downloader.audio_past_path, downloader.audio_live_path),
            "-c",
            "copy",
            "-progress",
            "pipe:1",
        ]
        if downloader.output_path.suffix.lower() == ".mp4":
            log.MERGE.info("Output is .mp4, adding '-movflags +faststart' for web compatibility.")
            ffmpeg_command.extend(["-movflags", "+faststart"])

        ffmpeg_command.extend(["-y", str(downloader.output_path.resolve())])

        log.MERGE.debug(f"Executing FFmpeg muxing: {' '.join(ffmpeg_command)}")
        stdout, stderr = await utils.run_process(ffmpeg_command, downloader.segments_dir)
        if READ_ERROR in stderr:
            downloader.merge_result = {"exit_code": None}
            log.MERGE.error(
                f"FFmpeg could not read all segments, so {downloader.output_path} is incomplete. "
                f"Keeping {downloader.segments_dir}. FFmpeg stderr:\n{stderr.decode(errors='ignore')}"
            )
            return
        downloader.merge_result = {"exit_code": 0, **_parse_progress(stdout.decode(errors="ignore"))}
        log.MERGE.info(f"Successfully merged video to {downloader.output_path}")

        if not downloader.options.keep_segments:
            log.MERGE.debug(f"Cleaning up temporary directory: {downloader.segments_dir}")
            await asyncio.to_thread(_remove_segments, downloader)
        else:
            log.MERGE.debug(f"Keeping temporary directory: {downloader.segments_dir}")

    except subprocess.CalledProcessError as e:
        downloader.merge_result = {"exit_code": e.returncode}
        log.MERGE.exception(f"FFmpeg failed to merge files. FFmpeg stderr:\n{e.stderr.decode()}\n")
    except Exception:
        log.MERGE.exception("An unexpected error occurred during merge.")
