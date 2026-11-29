import threading

from instarec.progress_bar import ProgressBar


def test_disabled_bar_starts_no_thread():
    before = set(threading.enumerate())
    bar = ProgressBar("LIVE STREAM", disable=True)
    bar.update(5)
    bar.close()
    assert set(threading.enumerate()) <= before
