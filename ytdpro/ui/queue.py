"""The download queue both pages build on.

:class:`QueueController` owns one page's share of the app-wide
:class:`~ytdpro.core.workers.DownloadPool`: it submits tasks, tracks which are
in flight, routes worker signals into the table model, and pauses, resumes or
cancels them. The pool is shared, so the "at once" limit holds across the Video
and Playlist pages together; everything past it waits as Queued.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView, QWidget

from ..core.formats import QualityPreset
from ..core.tasks import (
    DownloadTask,
    Progress,
    TaskStatus,
    format_bytes,
    format_duration,
    format_speed,
)
from ..core.workers import DownloadPool, DownloadWorker
from . import icons, theme
from .common import elide, make_menu
from .effects import SmoothScroller
from .playlist_model import (
    COL_CHECK,
    COL_ETA,
    COL_INDEX,
    COL_LENGTH,
    COL_PROGRESS,
    COL_SIZE,
    COL_SPEED,
    COL_STATUS,
    COL_TITLE,
    PlaylistModel,
)

_LINK_SPLIT = re.compile(r"[\s,]+")


def split_links(text: str) -> list[str]:
    """Every http(s) link in ``text`` (space, comma or newline separated), de-duplicated."""
    seen: list[str] = []
    for piece in _LINK_SPLIT.split(text.strip()):
        if piece.lower().startswith(("http://", "https://")) and piece not in seen:
            seen.append(piece)
    return seen


@dataclass
class QueueItem:
    """Everything one download needs; the page decides folder, quality and name."""

    task: DownloadTask
    destination: Path
    preset: QualityPreset
    output_template: str = "%(title)s.%(ext)s"


@dataclass
class QueueStats:
    """Aggregate figures for a summary line and the page's stat tiles."""

    total: int = 0
    queued: int = 0
    active: int = 0
    paused: int = 0
    done: int = 0
    failed: int = 0
    cancelled: int = 0
    percent: float = 0.0
    total_bytes: int = 0
    speed: float = 0.0
    eta: int = 0

    def describe(self) -> str:
        parts = []
        if self.active:
            parts.append(f"{self.active} downloading")
        if self.queued:
            parts.append(f"{self.queued} queued")
        if self.paused:
            parts.append(f"{self.paused} paused")
        parts.append(f"{self.done} done")
        if self.failed:
            parts.append(f"{self.failed} failed")
        if self.cancelled:
            parts.append(f"{self.cancelled} cancelled")
        return "  ·  ".join(parts)


class QueueController(QObject):
    changed = Signal()  # something moved: refresh summaries (coalesce on the page)
    busy_changed = Signal(bool)
    log = Signal(str)
    completed = Signal(object, str)  # DownloadTask, output path
    failed = Signal(object, str)  # DownloadTask, error
    run_finished = Signal(list)  # the DownloadTasks of the run that just ended

    def __init__(self, pool: DownloadPool, model: PlaylistModel, *, priority: int = 0,
                 label: Callable[[DownloadTask], str] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = pool
        self._model = model
        self._priority = priority
        self._label = label or (lambda t: elide(t.display_title, 40))
        self._inflight: set[int] = set()
        self.run_tasks: list[DownloadTask] = []

    # -- state ---------------------------------------------------------
    @property
    def busy(self) -> bool:
        return bool(self._inflight)

    def in_flight(self, task_id: int) -> bool:
        return task_id in self._inflight

    @property
    def inflight_count(self) -> int:
        return len(self._inflight)

    def is_paused(self, task_id: int) -> bool:
        return self._pool.is_paused(task_id)

    @property
    def all_paused(self) -> bool:
        """Every download of this page is paused (so the button offers Resume)."""
        return bool(self._inflight) and all(self._pool.is_paused(i) for i in self._inflight)

    # -- submitting ----------------------------------------------------
    def enqueue(self, items: Iterable[QueueItem], extras=None) -> int:
        items = [i for i in items if i.task.task_id not in self._inflight]
        if not items:
            return 0
        was_busy = self.busy
        if not was_busy:
            self.run_tasks = []
        for item in items:
            task = item.task
            task.quality = item.preset.label
            task.output_path = ""
            task.progress = Progress()
            self._model.set_status(task.task_id, TaskStatus.QUEUED)  # also clears the error
            worker = DownloadWorker(task, item.destination, item.preset,
                                    output_template=item.output_template, extras=extras)
            worker.signals.started.connect(self._on_started)
            worker.signals.progress.connect(self._on_progress)
            worker.signals.finished.connect(self._on_finished)
            worker.signals.failed.connect(self._on_failed)
            worker.signals.cancelled.connect(self._on_cancelled)
            worker.signals.message.connect(self._on_message)
            self._inflight.add(task.task_id)
            if task not in self.run_tasks:
                self.run_tasks.append(task)
            self._pool.submit(worker, self._priority)
        if not was_busy:
            self.busy_changed.emit(True)
        self.changed.emit()
        return len(items)

    # -- control -------------------------------------------------------
    def pause(self, task_id: int) -> None:
        if task_id not in self._inflight:
            return
        self._pool.pause(task_id)
        if not self._pool.is_started(task_id):
            # Still waiting for a slot: show it as paused straight away.
            self._model.set_status(task_id, TaskStatus.PAUSED)
        self.changed.emit()

    def resume(self, task_id: int) -> None:
        if task_id not in self._inflight:
            return
        self._pool.resume(task_id)
        task = self._model.task_by_id(task_id)
        if task is not None and task.status is TaskStatus.PAUSED:
            started = self._pool.is_started(task_id)
            self._model.set_status(
                task_id, TaskStatus.DOWNLOADING if started else TaskStatus.QUEUED
            )
        self.changed.emit()

    def pause_all(self) -> None:
        for task_id in list(self._inflight):
            self.pause(task_id)

    def resume_all(self) -> None:
        for task_id in list(self._inflight):
            self.resume(task_id)

    def toggle_pause(self) -> bool:
        """Pause everything, or resume if it is all paused. Returns the new paused state."""
        if self.all_paused:
            self.resume_all()
            return False
        self.pause_all()
        return True

    def cancel(self, task_id: int) -> None:
        if task_id in self._inflight:
            self._pool.cancel(task_id)

    def cancel_all(self) -> None:
        self._pool.cancel_many(list(self._inflight))

    # -- worker signals --------------------------------------------------
    @Slot(int)
    def _on_started(self, task_id: int) -> None:
        if task_id not in self._inflight:
            return
        self._model.set_status(task_id, TaskStatus.FETCHING)
        self.changed.emit()

    @Slot(int, object)
    def _on_progress(self, task_id: int, progress: Progress) -> None:
        if task_id not in self._inflight:
            # A queued update from the worker thread can land after the task
            # already ended (e.g. a parked download cancelled from the GUI).
            return
        if progress.status is TaskStatus.DOWNLOADING and self._pool.is_paused(task_id):
            return  # a last update raced the pause; keep the row on "Paused"
        self._model.update_progress(task_id, progress)
        self.changed.emit()

    @Slot(int, str)
    def _on_message(self, task_id: int, line: str) -> None:
        task = self._model.task_by_id(task_id)
        prefix = f"[{self._label(task)}] " if task else ""
        self.log.emit(f"{prefix}{line}")

    @Slot(int, str)
    def _on_finished(self, task_id: int, path: str) -> None:
        task = self._model.task_by_id(task_id)
        self._model.set_status(task_id, TaskStatus.COMPLETED)
        if task is not None:
            task.output_path = path
            if not task.title and path:
                task.title = Path(path).stem
            self.log.emit(f"Completed: {path}")
            self.completed.emit(task, path)
        self._done(task_id)

    @Slot(int, str)
    def _on_failed(self, task_id: int, error: str) -> None:
        self._model.set_status(task_id, TaskStatus.FAILED, error)
        task = self._model.task_by_id(task_id)
        prefix = f"[{self._label(task)}] " if task else ""
        self.log.emit(f"{prefix}Failed: {error}")
        if task is not None:
            self.failed.emit(task, error)
        self._done(task_id)

    @Slot(int)
    def _on_cancelled(self, task_id: int) -> None:
        self._model.set_status(task_id, TaskStatus.CANCELLED)
        self._done(task_id)

    def _done(self, task_id: int) -> None:
        self._pool.release(task_id)
        self._inflight.discard(task_id)
        self.changed.emit()
        if not self._inflight:
            self.busy_changed.emit(False)
            self.run_finished.emit(list(self.run_tasks))

    # -- figures ---------------------------------------------------------
    @staticmethod
    def stats(tasks: Iterable[DownloadTask]) -> QueueStats:
        s = QueueStats()
        percent = 0.0
        for t in tasks:
            s.total += 1
            status = t.status
            if status is TaskStatus.COMPLETED:
                s.done += 1
            elif status is TaskStatus.FAILED:
                s.failed += 1
            elif status is TaskStatus.CANCELLED:
                s.cancelled += 1
            elif status is TaskStatus.PAUSED:
                s.paused += 1
            elif status is TaskStatus.QUEUED:
                s.queued += 1
            elif status.is_active:
                s.active += 1
                s.speed += t.progress.speed
                s.eta = max(s.eta, t.progress.eta)
            percent += 100.0 if status is TaskStatus.COMPLETED else t.progress.percent
            s.total_bytes += t.progress.total_bytes
        s.percent = percent / s.total if s.total else 0.0
        return s


def stat_values(s: QueueStats) -> dict[str, str]:
    """Stat-tile text for a set of downloads."""
    return {
        "size": format_bytes(s.total_bytes),
        "speed": format_speed(s.speed),
        "eta": format_duration(s.eta) if s.active else "—",
    }


def make_queue_table(model, delegate, *, hidden: Iterable[int] = ()) -> QTableView:
    """The themed table used for both pages' queues."""
    table = QTableView()
    table.setObjectName("Queue")
    table.setModel(model)
    table.setItemDelegateForColumn(COL_PROGRESS, delegate)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideRight)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(38)
    table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    SmoothScroller(table)

    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
    header.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
    header.setHighlightSections(False)
    header.setMinimumSectionSize(30)
    for column, width in (
        (COL_CHECK, 36),
        (COL_INDEX, 44),
        (COL_LENGTH, 70),
        (COL_STATUS, 110),
        (COL_PROGRESS, 150),
        (COL_SIZE, 80),
        (COL_SPEED, 90),
        (COL_ETA, 64),
    ):
        table.setColumnWidth(column, width)
    for column in hidden:
        table.setColumnHidden(column, True)
    return table


# Columns dropped, in order, as a queue table gets narrower: (column, min width to show it)
RESPONSIVE_COLUMNS = ((COL_SIZE, 760), (COL_LENGTH, 700), (COL_ETA, 640), (COL_SPEED, 560),
                      (COL_INDEX, 460))


def fit_columns(table: QTableView, width: int, always_hidden: Iterable[int] = ()) -> None:
    always_hidden = set(always_hidden)
    for column, min_width in RESPONSIVE_COLUMNS:
        table.setColumnHidden(column, column in always_hidden or width < min_width)
    table.setColumnWidth(COL_PROGRESS, 150 if width >= 560 else 110)


def queue_menu(parent: QWidget, controller: QueueController, task: DownloadTask,
               *, retry: Callable[[DownloadTask], None] | None = None,
               remove: Callable[[DownloadTask], None] | None = None):
    """The right-click menu for one row of a queue."""
    menu = make_menu(parent)
    colour = theme.current().text_muted
    if controller.in_flight(task.task_id):
        if controller.is_paused(task.task_id):
            menu.addAction(icons.icon("play", colour, 16), "Resume this download",
                           lambda: controller.resume(task.task_id))
        else:
            menu.addAction(icons.icon("pause", colour, 16), "Pause this download",
                           lambda: controller.pause(task.task_id))
        menu.addAction(icons.icon("stop", colour, 16), "Cancel this download",
                       lambda: controller.cancel(task.task_id))
        menu.addSeparator()
    elif retry is not None and task.status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
        menu.addAction(icons.icon("retry", colour, 16), "Download again",
                       lambda: retry(task))
    menu.addAction(icons.icon("copy", colour, 16), "Copy video link",
                   lambda: QGuiApplication.clipboard().setText(task.url))
    menu.addAction(icons.icon("open", colour, 16), "Open in browser",
                   lambda: QDesktopServices.openUrl(QUrl(task.url)))
    if task.output_path:
        menu.addAction(
            icons.icon("folder", colour, 16),
            "Show in folder",
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(task.output_path).parent))
            ),
        )
    if task.error:
        menu.addSeparator()
        menu.addAction(icons.icon("error", colour, 16), "Copy error",
                       lambda: QGuiApplication.clipboard().setText(task.error))
    if remove is not None and not controller.in_flight(task.task_id):
        menu.addSeparator()
        menu.addAction(icons.icon("trash", colour, 16), "Remove from list",
                       lambda: remove(task))
    return menu
