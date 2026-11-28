import logging
from contextvars import ContextVar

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
