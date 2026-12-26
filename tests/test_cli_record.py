import asyncio
import logging
import os
import signal
import sys

import pytest
from fake_cdn import FakeCDN, recorded, stub_ffmpeg

from instarec import cli, instagram, interactive

TIMES = list(range(5000, 17000, 1000))
OPTIONS = ["--poll-interval", "0.01", "--past-segment-delay", "0"]


def run_record(tmp_path, ffmpeg, cdn=None, during=None):
    async def scenario():
        async with cdn or FakeCDN(TIMES, past=6) as server:
            argv = [server.url, str(tmp_path / "out.mkv"), "--ffmpeg-path", ffmpeg, *OPTIONS]
            task = asyncio.create_task(cli.main(cli.parse_args(argv)))
            if during:
                await asyncio.sleep(0.5)
                during()
            return await asyncio.wait_for(task, 10)

    return asyncio.run(scenario())


def test_exit_status_follows_the_merge(tmp_path):
    assert run_record(tmp_path, stub_ffmpeg(tmp_path)) == 0
    assert run_record(tmp_path, stub_ffmpeg(tmp_path, "#!/bin/sh\nexit 1\n")) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_stops_and_merges(tmp_path):
    cdn = FakeCDN(TIMES, past=6)
    cdn.ends = False
    assert run_record(tmp_path, stub_ffmpeg(tmp_path), cdn, lambda: os.kill(os.getpid(), signal.SIGTERM)) == 0
    assert recorded(tmp_path / "out.mkv") == TIMES


def test_missing_ffmpeg_is_noticed_before_recording(monkeypatch, tmp_path, caplog):
    async def main(args):
        raise AssertionError("started without ffmpeg")

    monkeypatch.setattr(sys, "argv", ["instarec", "alice", str(tmp_path / "o"), "--ffmpeg-path", "no-such-ffmpeg"])
    monkeypatch.setattr(cli, "configure_logging", lambda args: None)
    monkeypatch.setattr(cli, "main", main)
    with pytest.raises(SystemExit) as error:
        cli.main_entry()
    assert error.value.code == 1
    assert "ffmpeg was not found: no-such-ffmpeg" in caplog.text
    assert "started" not in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_ctrl_c_reaches_the_prompt_inside_asyncio(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda text: os.kill(os.getpid(), signal.SIGINT))

    async def scenario():
        with pytest.raises(KeyboardInterrupt):
            interactive._prompt("?")

    asyncio.run(scenario())


@pytest.fixture
def root_logging():
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)


def run_main_entry(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["instarec", *argv])
    monkeypatch.setattr(logging.getLogger(), "handlers", [])  # basicConfig() does nothing if there are any
    with pytest.raises(SystemExit) as error:
        cli.main_entry()
    return error.value.code


@pytest.mark.parametrize(("missing", "lines"), [((), 0), (("v-7000",), 2)])
def test_quiet_still_reports_missing_segments(monkeypatch, tmp_path, root_logging, missing, lines):
    cdn = FakeCDN(TIMES, past=6)
    cdn.answer = lambda method, name, count: 404 if name in missing else None
    log_file = tmp_path / "log.txt"
    argv = ["-q", "--log-file", str(log_file)]

    async def main(args):
        async with cdn as server:
            args.url_or_username = server.url
            return await cli_main(args)

    cli_main = cli.main
    monkeypatch.setattr(cli, "main", main)
    status = run_main_entry(
        monkeypatch, "x", str(tmp_path / "out.mkv"), "--ffmpeg-path", stub_ffmpeg(tmp_path), *OPTIONS, *argv
    )
    summary = [line for line in log_file.read_text().splitlines() if "[SUMMARY]" in line]
    assert (status, len(summary)) == (0, lines)
    if missing:
        assert "past 4/5 (missing 2), live 7/7" in summary[0]
        assert "1.0s at 0:02" in summary[1]


def test_the_log_file_is_utf8(monkeypatch, tmp_path, root_logging):
    log_file = tmp_path / "log.txt"
    encodings = []
    file_handler = logging.FileHandler
    monkeypatch.setattr(
        logging, "FileHandler", lambda path, **kwargs: encodings.append(kwargs) or file_handler(path, **kwargs)
    )
    cli.configure_logging(cli.parse_args(["alice", "out.mkv", "--log-file", str(log_file)]))
    assert encodings == [{"encoding": "utf-8"}]


@pytest.mark.parametrize("error", [KeyboardInterrupt, asyncio.CancelledError])
def test_an_aborted_run_exits_with_130(monkeypatch, tmp_path, root_logging, error):
    async def main(args):
        raise error

    monkeypatch.setattr(cli, "main", main)
    assert run_main_entry(monkeypatch, "x", str(tmp_path / "o.mkv"), "--ffmpeg-path", stub_ffmpeg(tmp_path)) == 130


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (instagram.NetworkError("no route"), "Network error: no route"),
        (instagram.AuthError("bad cookies"), "Authentication error: bad cookies"),
        (instagram.InstagramError("status 503"), "Instagram error: status 503"),
    ],
)
def test_errors_are_named_for_what_they_are(monkeypatch, caplog, error, message):
    def get_client(**kwargs):
        raise error

    monkeypatch.setattr(instagram, "get_client", get_client)
    assert asyncio.run(cli.resolve_mpd_url(cli.parse_args(["alice", "out.mkv"]))) is None
    assert message in caplog.text


def test_a_name_with_a_dot_gets_an_extension(monkeypatch, tmp_path, root_logging):
    outputs = []

    async def main(args):
        outputs.append(args.output_path)
        return 0

    monkeypatch.setattr(cli, "main", main)
    for name in ("john.doe", "out.mp4"):
        assert run_main_entry(monkeypatch, "x", name, "--ffmpeg-path", stub_ffmpeg(tmp_path)) == 0
    assert outputs == ["john.doe.mkv", "out.mp4"]
