import logging

import pytest

from instarec.cli import configure_logging, parse_args, record_options


def test_bare_form_implies_record():
    args = parse_args(["alice", "out.mkv"])
    assert (args.command, args.url_or_username, args.output_path) == ("record", "alice", "out.mkv")


def test_flags_before_the_input_still_imply_record():
    args = parse_args(["-v", "alice", "out.mkv", "--no-past"])
    assert (args.command, args.verbose, args.no_past) == ("record", True, True)


def test_explicit_record_reaches_a_user_named_watch():
    args = parse_args(["record", "watch", "out.mkv"])
    assert (args.command, args.url_or_username) == ("record", "watch")


def test_starec_argv():
    mpd = "https://cdn.example/live-dash/dash-abr/1.mpd"
    args = parse_args([mpd, "out.mkv", "--no-past", "--proxy", "socks5://p:1080", "--download-retries", "3"])
    options = record_options(args)
    assert (options.no_past, options.proxy, options.download_retries, options.progress) == (
        True,
        "socks5://p:1080",
        3,
        True,
    )


def test_watch_args():
    args = parse_args(["watch", "alice", "123", "--max-concurrent", "2", "-o", "{username}/{title}", "--no-past"])
    assert (args.command, args.targets, args.max_concurrent, args.output) == (
        "watch",
        ["alice", "123"],
        2,
        "{username}/{title}",
    )
    assert record_options(args).no_past
    assert not args.no_live_check
    assert parse_args(["watch", "alice", "--no-live-check"]).no_live_check


@pytest.mark.parametrize(
    "argv",
    [
        ["watch"],
        ["watch", "alice", "--any"],
        ["watch", "alice", "--cookies", "c.txt"],
        ["watch", "alice", "-o", "{nope}.mkv"],
        ["watch", "alice", "--max-concurrent", "0"],
        ["alice", "out.mkv", "--wait"],
        ["watch", "alice", "-i"],
    ],
)
def test_invalid_combinations(argv):
    with pytest.raises(SystemExit) as error:
        parse_args(argv)
    assert error.value.code == 2


def test_verbose_logging_keeps_httpcore_traces_out():
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging(parse_args(["-v", "alice", "out.mkv"]))
        assert logging.getLogger("httpcore").getEffectiveLevel() == logging.INFO
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
