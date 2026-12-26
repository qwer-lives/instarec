import logging
from contextvars import ContextVar
from pathlib import Path

FORMAT = "%(asctime)s - %(levelname)s - [%(task_name)s] - %(message)s"
LOGGER = logging.getLogger("instarec")
LOGGER.addHandler(logging.NullHandler())

RECORDING: ContextVar[str | None] = ContextVar("instarec_recording", default=None)


class _TaskLogger(logging.LoggerAdapter):
    def __init__(self, task_name: str):
        super().__init__(LOGGER, {"task_name": task_name})

    def process(self, msg, kwargs):
        recording = RECORDING.get()
        kwargs["extra"] = {**self.extra, "recording": recording}
        return (f"[{recording}] {msg}" if recording else msg), kwargs


class _RecordingFilter(logging.Filter):
    def __init__(self, recording: str):
        super().__init__()
        self.recording = recording

    def filter(self, record: logging.LogRecord) -> bool:
        return getattr(record, "recording", None) == self.recording


def add_recording_handler(path: str | Path, log_context: str) -> logging.Handler:
    """Also write the messages of the recording with this `log_context` to a file."""
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(FORMAT))
    handler.addFilter(_RecordingFilter(log_context))
    LOGGER.addHandler(handler)
    return handler


def remove_recording_handler(handler: logging.Handler) -> None:
    LOGGER.removeHandler(handler)
    handler.close()


MAIN = _TaskLogger("MAIN")
INIT = _TaskLogger("INIT")
API = _TaskLogger("API")
MPD = _TaskLogger("MPD")
PAST = _TaskLogger("PAST")
SEARCH = _TaskLogger("SEARCH")
LIVE_POLL = _TaskLogger("LIVE-POLL")
LIVE_DL = _TaskLogger("LIVE-DL")
MERGE = _TaskLogger("MERGE")
SUMMARY = _TaskLogger("SUMMARY")
WATCH = _TaskLogger("WATCH")
