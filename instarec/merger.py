import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from . import log, utils

if TYPE_CHECKING:
    from .downloader import StreamDownloader


def _parse_progress(output: str) -> dict[str, int | float]:
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    parsed: dict[str, int | float] = {}
    if values.get("total_size", "N/A").isdigit():
        parsed["output_bytes"] = int(values["total_size"])
    if values.get("out_time_us", "N/A").isdigit():
        parsed["out_seconds"] = int(values["out_time_us"]) / 1_000_000
    return parsed


def _concat_input(*parts: Path) -> str | None:
    """An ffmpeg `concat:` input that reads the non-empty parts back to back, or None if there are none."""
    paths = [str(part.resolve()) for part in parts if part.exists() and part.stat().st_size]
    return "concat:" + "|".join(paths) if paths else None


async def finalize_video(downloader: "StreamDownloader"):
    log.MERGE.debug("Starting final merge process...")

    video_input = _concat_input(downloader.video_past_path, downloader.video_live_path)
    audio_input = _concat_input(downloader.audio_past_path, downloader.audio_live_path)
    if video_input is None or audio_input is None:
        log.MERGE.error("No video or audio data was downloaded. Cannot create final file.")
        return

    try:
        ffmpeg_command = [
            downloader.options.ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            video_input,
            "-i",
            audio_input,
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
        stdout = await utils.run_process(ffmpeg_command)
        downloader.merge_result = {"exit_code": 0, **_parse_progress(stdout.decode(errors="ignore"))}
        log.MERGE.info(f"Successfully merged video to {downloader.output_path}")

        if not downloader.options.keep_segments:
            log.MERGE.debug(f"Cleaning up temporary directory: {downloader.segments_dir}")
            await asyncio.to_thread(shutil.rmtree, downloader.segments_dir)
        else:
            log.MERGE.debug(f"Keeping temporary directory: {downloader.segments_dir}")

    except subprocess.CalledProcessError as e:
        downloader.merge_result = {"exit_code": e.returncode}
        log.MERGE.exception(f"FFmpeg failed to merge files. FFmpeg stderr:\n{e.stderr.decode()}\n")
    except Exception:
        log.MERGE.exception("An unexpected error occurred during merge.")
