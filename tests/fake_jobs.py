"""Jobs for tests/test_child.py to run in a real child process (no network)."""

from __future__ import annotations

import os
import time

from ytdpro.core import engine
from ytdpro.core.tasks import Progress, TaskStatus


def echo(value, log_callback=None):
    if log_callback:
        log_callback(f"child pid {os.getpid()}")
    return {"value": value, "pid": os.getpid()}


def fail(message):
    raise RuntimeError(message)


def crash():
    os._exit(3)


def hang():
    time.sleep(600)


def ignore_cancel(cancel_event=None):
    time.sleep(600)  # never looks at cancel_event: the parent must kill it


def stream(chunks: int, chunk: int, cancel_event=None, pause_event=None,
           on_progress=None, throttle=None, log_callback=None):
    """Pretend to download ``chunks * chunk`` bytes as fast as the throttle allows."""
    done = 0
    start = time.monotonic()
    paused_seen = False
    for _ in range(chunks):
        if pause_event is not None and pause_event.is_set():
            paused_seen = True
            if on_progress:
                on_progress(Progress(status=TaskStatus.PAUSED))
            engine.wait_while_paused(pause_event, cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            raise engine.DownloadCancelled
        done += chunk
        if throttle is not None:
            throttle(done, lambda: bool(cancel_event and cancel_event.is_set()))
        if on_progress:
            on_progress(Progress(status=TaskStatus.DOWNLOADING, downloaded_bytes=done,
                                 total_bytes=chunks * chunk, percent=100 * done / (chunks * chunk)))
        time.sleep(0.001)
    return {"bytes": done, "seconds": time.monotonic() - start, "paused_seen": paused_seen}


def hold_the_gil(n: int):
    """Catastrophic regex backtracking: runs in C and never releases the GIL."""
    import re

    return bool(re.match(r"(a+)+$", "a" * n + "b"))
