from dataclasses import dataclass


@dataclass
class RecordOptions:
    """Settings for one recording. The defaults are the command-line defaults."""

    poll_interval: float = 2.0
    max_search_requests: int = 50
    download_retries: int = 5
    download_retry_delay: float = 1.0
    check_url_retries: int = 3
    proxy: str | None = None
    end_stream_miss_threshold: int = 30000
    search_chunk_size: int = 500
    live_end_timeout: float = 180.0
    no_past: bool = False
    past_segment_delay: float = 0.1
    keep_segments: bool = False
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    preferred_video_ids: list[str] | None = None
    preferred_audio_ids: list[str] | None = None
    progress: bool = False
