"""Run yt-dlp work in a child process, so it can never stall the window.

yt-dlp does a lot of pure-Python work: regex scans over YouTube's multi-MB
player script, cookie decryption, big JSON documents. While a thread does
that it holds Python's global interpreter lock, and every other thread in
the process, the GUI thread included, waits. With several downloads that
froze the window for seconds at a time. A separate process has its own
interpreter and its own lock, so the window process only ever relays
messages.

:func:`run_job` (parent side) starts a child, relays its progress and log
lines, forwards pause and cancel, hands it its bandwidth cap, and terminates
it if it does not stop when asked. :func:`_child_main` is the child side.
No Qt here: the child never imports the GUI.
"""

from __future__ import annotations

import contextlib
import importlib
import inspect
import multiprocessing
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from . import engine
from .bandwidth import GOVERNOR, ChildThrottle, Flow
from .tasks import Progress, TaskStatus

# "spawn" everywhere: forking a process that runs Qt is unsafe, and spawn is
# what Windows and macOS do anyway, so every platform behaves the same.
CTX = multiprocessing.get_context("spawn")

POLL_S = 0.1  # how often the relay checks for pause/cancel and a dead child
CANCEL_GRACE_S = 4.0  # after a cancel, how long the child gets before it is killed
PROGRESS_INTERVAL_S = 0.1  # the child sends at most this many progress updates/s

# The callables a child may run, as "module:function" (tests add their own).
JOBS = {
    "download": "ytdpro.core.engine:download",
    "video_info": "ytdpro.core.child:_video_info",
    "playlist": "ytdpro.core.engine:fetch_playlist",
    "self_test": "ytdpro.core.child:_self_test",
}


class ChildError(Exception):
    """The child's job failed; the message is already user-facing."""


class ChildCrashed(ChildError):
    """The child process died without reporting a result."""


@dataclass
class ChildSetup:
    """Process-wide state the child needs from the parent."""

    cookies: engine.CookieSource = field(default_factory=engine.CookieSource)

    @classmethod
    def current(cls) -> ChildSetup:
        return cls(cookies=engine.cookie_source())


def _video_info(url: str, log_callback=None) -> dict:
    # Strip anything that is not plain data, so the result can be pickled.
    import yt_dlp

    return yt_dlp.YoutubeDL.sanitize_info(engine.fetch_video_info(url, log_callback))


def _self_test() -> str:
    import sys

    import yt_dlp

    # The child must not load the GUI: that would cost memory and start-up time.
    # (PyInstaller's Qt runtime hook loads QtCore in every process; that is fine.)
    gui = sorted(name for name in sys.modules
                 if name in ("PySide6.QtGui", "PySide6.QtWidgets") or name.startswith("ytdpro.ui"))
    if gui:
        raise RuntimeError(f"the download process imported the GUI: {', '.join(gui)}")
    return f"pid {os.getpid()}, yt-dlp {yt_dlp.version.__version__}"


def _resolve(target: str) -> Callable:
    module, _, name = JOBS.get(target, target).partition(":")
    return getattr(importlib.import_module(module), name)


# ----------------------------------------------------------------------
# child side
# ----------------------------------------------------------------------
def _child_main(conn, target: str, kwargs: dict, setup: ChildSetup,
                cancel_event, pause_event, cap) -> None:
    engine.set_cookie_source(setup.cookies)
    send_lock = threading.Lock()

    def send(kind: str, payload) -> None:
        # A broken pipe means the parent is gone: there is no one to tell.
        with send_lock, contextlib.suppress(BrokenPipeError, OSError):
            conn.send((kind, payload))

    last_progress = [0.0]

    def on_progress(progress: Progress) -> None:
        now = time.monotonic()
        # Phase changes always go through; byte counts are rate-limited.
        if (progress.status is TaskStatus.DOWNLOADING
                and now - last_progress[0] < PROGRESS_INTERVAL_S):
            return
        last_progress[0] = now
        send("progress", progress)

    func = _resolve(target)
    call = dict(kwargs)
    hooks = {
        "cancel_event": cancel_event,
        "pause_event": pause_event,
        "on_progress": on_progress,
        "throttle": ChildThrottle(lambda: cap.value).report,
        "log_callback": lambda line: send("log", line),
    }
    accepted = inspect.signature(func).parameters
    call.update({name: hook for name, hook in hooks.items() if name in accepted})
    try:
        result = func(**call)
    except engine.DownloadCancelled:
        send("cancelled", None)
    except BaseException as exc:  # report everything; the parent decides
        send("error", str(exc) or type(exc).__name__)
    else:
        send("done", result)
    finally:
        conn.close()


# ----------------------------------------------------------------------
# parent side
# ----------------------------------------------------------------------
def run_job(
    target: str,
    kwargs: dict,
    *,
    on_progress: Callable[[Progress], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    kill_event: threading.Event | None = None,
    share_bandwidth: bool = False,
):
    """Run ``target(**kwargs)`` in a child process and return its result.

    Blocks the calling (worker) thread, never the GUI: waiting on the pipe
    releases the interpreter lock. Raises :class:`engine.DownloadCancelled`
    after a cancel, :class:`ChildError` with a user-facing message on failure.
    ``kill_event`` ends the child at once (used when the app quits).
    """
    receiver, sender = CTX.Pipe(duplex=False)
    child_cancel, child_pause = CTX.Event(), CTX.Event()
    cap = CTX.Value("d", 0.0, lock=False)
    process = CTX.Process(
        target=_child_main,
        args=(sender, target, kwargs, ChildSetup.current(), child_cancel, child_pause, cap),
        daemon=True,
        name=f"ytdpro-{target}",
    )
    flow: Flow | None = None
    if share_bandwidth:
        flow = GOVERNOR.open()
        flow.on_cap = lambda value: setattr(cap, "value", float(value or 0.0))
        cap.value = float(flow.cap or 0.0)
    process.start()
    sender.close()  # only the child writes; EOF on our end then means it exited

    cancelled_at: float | None = None
    try:
        while True:
            if kill_event is not None and kill_event.is_set():
                raise engine.DownloadCancelled
            if cancel_event is not None and cancel_event.is_set() and cancelled_at is None:
                cancelled_at = time.monotonic()
                child_cancel.set()
            if cancelled_at is not None and time.monotonic() - cancelled_at > CANCEL_GRACE_S:
                raise engine.DownloadCancelled  # it did not stop in time: the finally kills it
            if pause_event is not None and pause_event.is_set() != child_pause.is_set():
                (child_pause.set if pause_event.is_set() else child_pause.clear)()

            if not receiver.poll(POLL_S):
                if not process.is_alive() and not receiver.poll(0):
                    raise ChildCrashed(
                        f"The download process stopped unexpectedly "
                        f"(exit code {process.exitcode})."
                    )
                continue
            try:
                kind, payload = receiver.recv()
            except EOFError:
                process.join(1)
                raise ChildCrashed(
                    f"The download process stopped unexpectedly (exit code {process.exitcode})."
                ) from None
            if kind == "progress":
                if flow is not None and payload.status is TaskStatus.DOWNLOADING:
                    flow.account(payload.downloaded_bytes)
                if on_progress is not None:
                    on_progress(payload)
            elif kind == "log":
                if on_log is not None:
                    on_log(payload)
            elif kind == "done":
                return payload
            elif kind == "cancelled":
                raise engine.DownloadCancelled
            elif kind == "error":
                if cancelled_at is not None:
                    raise engine.DownloadCancelled
                raise ChildError(payload)
    finally:
        if flow is not None:
            GOVERNOR.close(flow)
        receiver.close()
        process.join(0.5)
        if process.is_alive():
            process.terminate()
            process.join(2)
        if process.is_alive():
            process.kill()
            process.join(1)
