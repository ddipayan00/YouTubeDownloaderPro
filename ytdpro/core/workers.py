"""Qt-side concurrency: runnables that drive the engine off the GUI thread.

Every yt-dlp call runs in a child process (:mod:`ytdpro.core.child`), driven by
a ``QRunnable`` on a ``QThreadPool`` that only relays its messages. So yt-dlp
never competes with the window for Python's interpreter lock. Results travel
back as signals, which Qt delivers on the GUI thread, so no widget is ever
touched from a worker.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from . import child, engine
from .formats import QualityPreset
from .tasks import DownloadTask, Progress, TaskStatus

# yt-dlp fires its progress hook far faster than a UI can usefully repaint.
PROGRESS_INTERVAL_S = 0.12


class DownloadSignals(QObject):
    started = Signal(int)  # task_id
    progress = Signal(int, object)  # task_id, Progress
    finished = Signal(int, str)  # task_id, output path
    failed = Signal(int, str)  # task_id, error message
    cancelled = Signal(int)  # task_id
    message = Signal(int, str)  # task_id, log line


class DownloadWorker(QRunnable):
    """Downloads one task, reporting progress through :class:`DownloadSignals`.

    The download itself runs in a child process; set ``in_process`` to run it
    on this thread instead (tests that fake the engine do).
    """

    in_process = False

    def __init__(
        self,
        task: DownloadTask,
        destination: Path,
        preset: QualityPreset,
        *,
        cancel_event: threading.Event | None = None,
        concurrent_fragments: int = 4,
        output_template: str = "%(title)s.%(ext)s",
        extras: engine.DownloadExtras | None = None,
    ) -> None:
        super().__init__()
        self.signals = DownloadSignals()
        self.extras = extras
        self.task = task
        self.destination = destination
        self.preset = preset
        self.cancel_event = cancel_event or threading.Event()
        self.pause_event = threading.Event()  # set = paused
        self.kill_event = threading.Event()  # set = the app is quitting: stop now
        self.concurrent_fragments = concurrent_fragments
        self.output_template = output_template
        self._last_emit = 0.0
        self.priority = 0
        # A worker paused before it got a thread "parks": it gives the slot back
        # so other queued downloads can use it, and the pool re-queues it on resume.
        self._park_lock = threading.Lock()
        self.parked = False
        self.started = False
        # Python keeps the reference (DownloadPool._workers), so Qt must not
        # delete the C++ object out from under a later cancel() call. That also
        # lets a parked worker be started again.
        self.setAutoDelete(False)

    def cancel(self) -> None:
        self.cancel_event.set()

    def kill(self) -> None:
        self.cancel_event.set()
        self.kill_event.set()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    @property
    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def _on_progress(self, progress: Progress) -> None:
        now = time.monotonic()
        # Always let a phase change (e.g. downloading -> merging) through.
        throttled = now - self._last_emit < PROGRESS_INTERVAL_S
        if progress.status is TaskStatus.DOWNLOADING and throttled:
            return
        self._last_emit = now
        self.signals.progress.emit(self.task.task_id, progress)

    def _on_log(self, line: str) -> None:
        self.signals.message.emit(self.task.task_id, line)

    def _download(self) -> str:
        args = dict(
            task=self.task,
            destination=self.destination,
            preset=self.preset,
            concurrent_fragments=self.concurrent_fragments,
            output_template=self.output_template,
            extras=self.extras,
        )
        if self.in_process:
            return engine.download(**args, cancel_event=self.cancel_event,
                                   pause_event=self.pause_event,
                                   on_progress=self._on_progress, log_callback=self._on_log)
        try:
            return child.run_job(
                "download", args,
                on_progress=self._on_progress, on_log=self._on_log,
                cancel_event=self.cancel_event, pause_event=self.pause_event,
                kill_event=self.kill_event, share_bandwidth=True,
            )
        except child.ChildError as exc:
            raise RuntimeError(str(exc)) from exc

    @Slot()
    def run(self) -> None:
        task_id = self.task.task_id
        # Checked under the lock DownloadPool.cancel/resume take, so a cancel or
        # resume that races this start is never lost.
        with self._park_lock:
            cancelled = self.cancel_event.is_set()
            # Paused before it got a thread: park instead of holding the slot,
            # so a paused queue never blocks downloads queued behind it.
            parked = not cancelled and self.pause_event.is_set()
            self.parked = parked
            self.started = not cancelled and not parked
        if cancelled:
            # A task cancelled while still queued never starts work.
            self.signals.cancelled.emit(task_id)
            return
        if parked:
            self.signals.progress.emit(task_id, Progress(status=TaskStatus.PAUSED))
            return

        self.signals.started.emit(task_id)
        self.signals.progress.emit(task_id, Progress(status=TaskStatus.FETCHING))
        try:
            path = self._download()
        except engine.DownloadCancelled:
            self.signals.cancelled.emit(task_id)
        except Exception as exc:
            self.signals.failed.emit(task_id, str(exc))
        else:
            self.signals.finished.emit(task_id, path)


class PlaylistSignals(QObject):
    ready = Signal(str, object)  # playlist title, list[DownloadTask]
    failed = Signal(str)
    message = Signal(str)


class PlaylistFetchWorker(QRunnable):
    """Resolves a playlist URL into tasks without blocking the GUI."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.signals = PlaylistSignals()
        self.url = url

    @Slot()
    def run(self) -> None:
        try:
            title, tasks = child.run_job("playlist", {"url": self.url},
                                         on_log=self.signals.message.emit)
        except Exception as exc:
            self.signals.failed.emit(str(exc))
        else:
            self.signals.ready.emit(title, tasks)


class VideoInfoSignals(QObject):
    ready = Signal(object)  # yt-dlp info dict
    failed = Signal(str)
    message = Signal(str)


class VideoInfoWorker(QRunnable):
    """Resolves a single video URL's metadata."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.signals = VideoInfoSignals()
        self.url = url

    @Slot()
    def run(self) -> None:
        try:
            info = child.run_job("video_info", {"url": self.url},
                                 on_log=self.signals.message.emit)
        except Exception as exc:
            self.signals.failed.emit(str(exc))
        else:
            self.signals.ready.emit(info)


class DownloadPool:
    """One queue for every download in the app, ``max_parallel`` running at once.

    The Video and Playlist pages share a single pool, so the limit holds across
    both: anything submitted beyond it waits its turn as "Queued". Higher
    ``priority`` work is started first (single videos jump ahead of a long
    playlist backlog); equal priorities run first-in, first-out.
    """

    def __init__(self, max_parallel: int = 3) -> None:
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max(1, max_parallel))
        self._workers: dict[int, DownloadWorker] = {}

    @property
    def max_parallel(self) -> int:
        return self._pool.maxThreadCount()

    def set_max_parallel(self, value: int) -> None:
        """Widen or narrow the pool. Downloads already running are left alone."""
        self._pool.setMaxThreadCount(max(1, value))

    @property
    def active_count(self) -> int:
        return self._pool.activeThreadCount()

    def submit(self, worker: DownloadWorker, priority: int = 0) -> None:
        worker.priority = priority
        self._workers[worker.task.task_id] = worker
        self._pool.start(worker, priority)

    def has(self, task_id: int) -> bool:
        return task_id in self._workers

    def cancel(self, task_id: int) -> None:
        worker = self._workers.get(task_id)
        if worker is None:
            return
        worker.cancel()
        with worker._park_lock:
            parked, worker.parked = worker.parked, False
        if parked:
            # It holds no thread, so nothing else will report the cancel.
            worker.signals.cancelled.emit(task_id)

    def cancel_many(self, task_ids) -> None:
        for task_id in list(task_ids):
            self.cancel(task_id)

    def cancel_all(self) -> None:
        self.cancel_many(list(self._workers))

    def pause(self, task_id: int) -> None:
        worker = self._workers.get(task_id)
        if worker is not None:
            worker.pause()

    def pause_many(self, task_ids) -> None:
        for task_id in list(task_ids):
            self.pause(task_id)

    def resume(self, task_id: int) -> None:
        worker = self._workers.get(task_id)
        if worker is None:
            return
        worker.resume()
        with worker._park_lock:
            parked, worker.parked = worker.parked, False
        if parked:
            self._pool.start(worker, worker.priority)

    def resume_many(self, task_ids) -> None:
        for task_id in list(task_ids):
            self.resume(task_id)

    def pause_all(self) -> None:
        self.pause_many(list(self._workers))

    def resume_all(self) -> None:
        self.resume_many(list(self._workers))

    def is_paused(self, task_id: int) -> bool:
        worker = self._workers.get(task_id)
        return worker is not None and worker.is_paused

    def is_started(self, task_id: int) -> bool:
        worker = self._workers.get(task_id)
        return worker is not None and worker.started

    @property
    def any_paused(self) -> bool:
        return any(w.is_paused for w in self._workers.values())

    def release(self, task_id: int) -> None:
        """Drop a finished worker so its signals object can be collected."""
        self._workers.pop(task_id, None)

    def shutdown(self, timeout_ms: int = 3000) -> bool:
        """Stop every download now (the app is quitting) and wait for the threads."""
        for worker in list(self._workers.values()):
            worker.kill()
        self._pool.clear()  # never start what is still queued
        return self._pool.waitForDone(timeout_ms)

    def wait_for_done(self, timeout_ms: int = 5000) -> bool:
        return self._pool.waitForDone(timeout_ms)
