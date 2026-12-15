"""yt-dlp work runs in a child process: results, errors, crashes, cancel, pause,
bandwidth caps, and the reason for it all -- the window never stalls."""

from __future__ import annotations

import os
import threading
import time

import pytest

from ytdpro.core import child, engine
from ytdpro.core.bandwidth import GOVERNOR

J = "tests.fake_jobs:"


@pytest.fixture(autouse=True)
def _no_limit():
    GOVERNOR.set_total_limit(0)
    yield
    GOVERNOR.set_total_limit(0)


def test_result_and_log_come_back_from_another_process():
    lines = []
    result = child.run_job(J + "echo", {"value": 42}, on_log=lines.append)
    assert result["value"] == 42
    assert result["pid"] != os.getpid()
    assert lines == [f"child pid {result['pid']}"]


def test_an_unknown_job_is_reported_not_hung():
    with pytest.raises(child.ChildError, match="No module named"):
        child.run_job("no_such_module:job", {})


def test_errors_keep_their_message():
    with pytest.raises(child.ChildError, match="no such video"):
        child.run_job(J + "fail", {"message": "no such video"})


def test_a_crashing_child_is_reported():
    with pytest.raises(child.ChildCrashed, match="exit code 3"):
        child.run_job(J + "crash", {})


def test_cancel_kills_a_child_that_ignores_it(monkeypatch):
    monkeypatch.setattr(child, "CANCEL_GRACE_S", 0.5)
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    start = time.monotonic()
    with pytest.raises(engine.DownloadCancelled):
        child.run_job(J + "ignore_cancel", {}, cancel_event=cancel)
    assert time.monotonic() - start < 6


def test_kill_is_immediate():
    kill = threading.Event()
    threading.Timer(0.5, kill.set).start()
    start = time.monotonic()
    with pytest.raises(engine.DownloadCancelled):
        child.run_job(J + "hang", {}, kill_event=kill)
    assert time.monotonic() - start < 5


def test_cancel_and_pause_reach_the_child():
    pause, cancel = threading.Event(), threading.Event()
    statuses = []
    pause.set()
    threading.Timer(1.5, pause.clear).start()
    result = child.run_job(J + "stream", {"chunks": 50, "chunk": 1000},
                           pause_event=pause, cancel_event=cancel,
                           on_progress=lambda p: statuses.append(p.status.value))
    assert result["paused_seen"] and "Paused" in statuses

    threading.Timer(1.0, cancel.set).start()
    with pytest.raises(engine.DownloadCancelled):
        child.run_job(J + "stream", {"chunks": 100000, "chunk": 1000}, cancel_event=cancel)


def test_the_parent_caps_the_childs_bandwidth():
    GOVERNOR.set_total_limit(2 * 1024 * 1024)  # 2 MiB/s, all to the one download
    result = child.run_job(J + "stream", {"chunks": 40, "chunk": 100 * 1024},
                           share_bandwidth=True)
    # 4000 KiB at 2 MiB/s is ~2 s (less the token bucket's initial burst).
    assert result["seconds"] > 1.4
    assert GOVERNOR.flow_count == 0


def test_window_thread_stays_responsive_while_a_child_holds_its_gil():
    """The reason for child processes: C code that holds the GIL for seconds."""
    lateness = []
    done = threading.Event()

    failure = []

    def run():
        try:
            child.run_job(J + "hold_the_gil", {"n": 25})
        except Exception as exc:
            failure.append(exc)
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    last = time.perf_counter()
    deadline = last + 120
    while not done.wait(0.01):
        assert time.perf_counter() < deadline, "the job never finished"
        now = time.perf_counter()
        lateness.append(now - last - 0.01)
        last = now
    assert not failure, failure
    assert lateness and max(lateness) < 0.25
