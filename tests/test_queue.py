"""The shared download queue, driven end to end with a fake downloader.

No network: ``engine.download`` is replaced by a stub that "downloads" for a
short while, honouring pause and cancel, and records how many run at once.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ytdpro.core import engine  # noqa: E402
from ytdpro.core.formats import preset_by_label  # noqa: E402
from ytdpro.core.tasks import DownloadTask, Progress, TaskStatus  # noqa: E402
from ytdpro.core.workers import DownloadPool, DownloadWorker  # noqa: E402
from ytdpro.ui.playlist_model import PlaylistModel  # noqa: E402
from ytdpro.ui.queue import QueueController, QueueItem, split_links  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakeDownloads:
    def __init__(self, seconds: float = 0.25) -> None:
        self.seconds = seconds
        self.lock = threading.Lock()
        self.running = 0
        self.peak = 0
        self.started: list[str] = []

    def __call__(self, task, destination, preset, *, cancel_event=None, pause_event=None,
                 on_progress=None, **_kwargs) -> str:
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.started.append(task.url)
        try:
            steps = 10
            for i in range(steps):
                engine.wait_while_paused(
                    pause_event, cancel_event,
                    on_paused=lambda: on_progress and on_progress(
                        Progress(status=TaskStatus.PAUSED)),
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise engine.DownloadCancelled
                time.sleep(self.seconds / steps)
                if on_progress:
                    on_progress(Progress(status=TaskStatus.DOWNLOADING,
                                         percent=(i + 1) * 100 / steps, total_bytes=1000,
                                         title=f"Title of {task.url}"))
            return f"/tmp/{task.url.rsplit('/', 1)[-1]}.mp4"
        finally:
            with self.lock:
                self.running -= 1


@pytest.fixture
def fake(monkeypatch):
    downloads = FakeDownloads()
    monkeypatch.setattr(engine, "download", downloads)
    # A spawned child would not see the monkeypatch: run on the worker thread.
    monkeypatch.setattr(DownloadWorker, "in_process", True)
    return downloads


def wait_until(app, condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


def make_queue(pool, priority=0):
    model = PlaylistModel()
    return model, QueueController(pool, model, priority=priority)


def add(model, queue, urls, tmp_path):
    tasks = [DownloadTask(url=u) for u in urls]
    model.append_tasks(tasks)
    preset = preset_by_label("Best available")
    queue.enqueue([QueueItem(t, tmp_path, preset) for t in tasks])
    return tasks


def test_split_links():
    text = "https://a.example/1\nhttps://b.example/2, https://a.example/1  junk http://c/3"
    assert split_links(text) == ["https://a.example/1", "https://b.example/2", "http://c/3"]


def test_limit_holds_across_two_pages(app, fake, tmp_path):
    pool = DownloadPool(max_parallel=2)
    videos_model, videos = make_queue(pool, priority=1)
    playlist_model, playlist = make_queue(pool)
    finished = []
    videos.run_finished.connect(lambda run: finished.append("videos"))
    playlist.run_finished.connect(lambda run: finished.append("playlist"))

    p_tasks = add(playlist_model, playlist, [f"https://p/{i}" for i in range(4)], tmp_path)
    v_tasks = add(videos_model, videos, [f"https://v/{i}" for i in range(2)], tmp_path)

    assert wait_until(app, lambda: len(finished) == 2, timeout=20)
    assert fake.peak == 2  # never more than the shared limit
    assert all(t.status is TaskStatus.COMPLETED for t in p_tasks + v_tasks)
    # Single videos jump ahead of the playlist backlog.
    later = fake.started[2:]
    assert set(later[:2]) == {"https://v/0", "https://v/1"}
    # The real title arrives with the first progress update.
    assert v_tasks[0].title == "Title of https://v/0"


def test_paused_queued_task_frees_its_slot(app, fake, tmp_path):
    pool = DownloadPool(max_parallel=1)
    model, queue = make_queue(pool)
    first, second = add(model, queue, ["https://x/1", "https://x/2"], tmp_path)
    queue.pause(second.task_id)  # still waiting: it should not hold the only slot later
    assert second.status is TaskStatus.PAUSED

    assert wait_until(app, lambda: first.status is TaskStatus.COMPLETED)
    app.processEvents()
    assert fake.started == ["https://x/1"]  # parked, not running
    assert queue.busy

    queue.resume(second.task_id)
    assert wait_until(app, lambda: second.status is TaskStatus.COMPLETED)
    assert not queue.busy


def test_cancel_parked_and_running(app, fake, tmp_path):
    pool = DownloadPool(max_parallel=1)
    model, queue = make_queue(pool)
    ended = []
    queue.run_finished.connect(ended.append)
    a, b, c = add(model, queue, ["https://y/1", "https://y/2", "https://y/3"], tmp_path)
    queue.pause_all()
    try:
        assert wait_until(app, lambda: a.status is TaskStatus.PAUSED
                          and b.status is TaskStatus.PAUSED and c.status is TaskStatus.PAUSED)
        assert queue.all_paused
    finally:
        queue.cancel_all()  # never leave a paused thread behind to block shutdown
    assert wait_until(app, lambda: bool(ended))
    assert [t.status for t in (a, b, c)] == [TaskStatus.CANCELLED] * 3


def test_widening_the_pool_starts_more(app, fake, tmp_path):
    fake.seconds = 0.4
    pool = DownloadPool(max_parallel=1)
    model, queue = make_queue(pool)
    tasks = add(model, queue, [f"https://z/{i}" for i in range(3)], tmp_path)
    pool.set_max_parallel(3)
    assert wait_until(app, lambda: all(t.status is TaskStatus.COMPLETED for t in tasks))
    assert fake.peak >= 2
