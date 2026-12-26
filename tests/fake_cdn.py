import re
import struct
import sys
from pathlib import Path

from aiohttp import web

from instarec import RecordOptions, StreamDownloader

DURATION = 1000
AUDIO_LEAD = 100  # audio segments start this much before the video segment they are named after
FFMPEG = f"""#!{sys.executable}
import sys
from pathlib import Path

args = sys.argv[1:]
inputs = [args[i + 1].removeprefix("concat:").split("|") for i, arg in enumerate(args) if arg == "-i"]
data = b"".join(Path(name).read_bytes() for names in inputs for name in names)
Path(args[-1]).write_bytes(data)
Path(args[-1] + ".args").write_text(" ".join(args))
print("total_size=%d\\nout_time_us=1500000" % len(data))
"""


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def sidx(version: int, earliest: int, durations: list[int]) -> bytes:
    times = struct.pack(">II" if version == 0 else ">QQ", earliest, 0)
    refs = b"".join(struct.pack(">III", 1000, d, 0x90000000) for d in durations)
    header = bytes([version, 0, 0, 0]) + struct.pack(">II", 1, 1000)
    return box(b"sidx", header + times + struct.pack(">HH", 0, len(durations)) + refs)


def segment(kind: str, t: int) -> bytes:
    # The time of the next segment comes from the video's sidx, so the audio can lead without breaking the chain
    start = t if kind == "v" else t - AUDIO_LEAD
    return (
        box(b"styp", b"msdh") + sidx(0, start, [DURATION]) + box(b"moof", b"") + box(b"mdat", f"<{kind}{t}>".encode())
    )


class FakeCDN:
    """Serves the segments of `times`: the first `past` ones at once, then one more per manifest request."""

    def __init__(self, times: list[int], past: int, window: int = 4):
        self.times = times
        self.published = past
        self.window = window
        self.ends = True
        self.close_connections = False
        self.requests: list[tuple[str, str]] = []
        self.user_agents: set[str] = set()
        self.answer = lambda method, name, count: None  # returns a status, a body or an awaitable to override one

    def manifest(self) -> str:
        listed = self.times[max(0, self.published - self.window) : self.published]
        timeline = "".join(f'<S t="{t}" d="{DURATION}"/>' for t in listed)
        representations = "".join(
            f'<AdaptationSet><Representation id="{kind}" mimeType="{media}/mp4" bandwidth="1"><SegmentTemplate '
            f'initialization="{kind}-init" media="{kind}-$Time$"><SegmentTimeline>{timeline}</SegmentTimeline>'
            "</SegmentTemplate></Representation></AdaptationSet>"
            for kind, media in (("v", "video"), ("a", "audio"))
        )
        return (
            f'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" publishFrameTime="{self.times[0]}">'
            f"<Period>{representations}</Period></MPD>"
        )

    async def handle(self, request: web.Request) -> web.Response:
        response = await self.respond(request)
        if self.close_connections:
            response.force_close()
        return response

    async def respond(self, request: web.Request) -> web.Response:
        name = request.path.rsplit("/", 1)[1]
        self.requests.append((request.method, name))
        self.user_agents.add(request.headers["User-Agent"])
        answer = self.answer(request.method, name, self.requests.count((request.method, name)))
        if hasattr(answer, "__await__"):
            answer = await answer
        if isinstance(answer, int):
            return web.Response(status=answer, text=str(answer))
        if answer is not None:
            return web.Response(body=answer)
        if name == "1.mpd":
            ended = self.ends and self.published == len(self.times)
            response = web.Response(text=self.manifest(), headers={"x-fb-video-broadcast-ended": "1"} if ended else {})
            self.published = min(self.published + 1, len(self.times))
            return response
        if name.endswith("-init"):
            return web.Response(body=f"<{name}>".encode())
        kind, t = re.fullmatch(r"([va])-(\d+)", name).groups()
        exists = int(t) in self.times[: self.published]
        return web.Response(body=segment(kind, int(t))) if exists else web.Response(status=404, text="404")

    async def __aenter__(self):
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self.handle)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{self._runner.addresses[0][1]}/live-dash/1.mpd"
        return self

    async def __aexit__(self, *exc):
        await self._runner.cleanup()

    def heads(self) -> int:
        return sum(method == "HEAD" for method, _ in self.requests)


def stub_ffmpeg(directory: Path, script: str = FFMPEG) -> str:
    path = directory / "ffmpeg"
    path.write_text(script)
    path.chmod(0o755)
    return str(path)


def make_downloader(cdn: FakeCDN, output: Path, **options) -> StreamDownloader:
    defaults = {"poll_interval": 0.01, "past_segment_delay": 0, "download_retry_delay": 0.01}
    if "ffmpeg_path" not in options:
        defaults["ffmpeg_path"] = stub_ffmpeg(output.parent)
    return StreamDownloader(cdn.url, output, RecordOptions(**defaults | options))


def recorded(output: Path, kind: str = "v") -> list[int]:
    return [int(t) for t in re.findall(rf"<{kind}(\d+)>".encode(), output.read_bytes())]
