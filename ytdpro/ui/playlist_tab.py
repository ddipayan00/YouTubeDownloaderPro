"""The Playlist page: fetch a playlist and download its videos in parallel."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QSortFilterProxyModel,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSpinBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..core.formats import preset_by_label
from ..core.history import HistoryEntry
from ..core.tasks import DownloadTask, Progress, TaskStatus
from ..core.workers import DownloadPool, DownloadWorker, PlaylistFetchWorker
from ..settings import MAX_PARALLEL, MIN_PARALLEL, Settings
from . import icons, theme
from .common import Card, button, elide, looks_like_url, make_menu
from .effects import AnimatedProgressBar, SmoothScroller, ToastSpec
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
    ProgressDelegate,
)
from .quality import QualityCombo
from .theme import Palette
from .widgets import ResponsiveRow, ToggleSwitch

_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Columns dropped, in order, as the table gets narrower: (column, min table width to show it)
_RESPONSIVE_COLUMNS = ((COL_SIZE, 760), (COL_LENGTH, 700), (COL_ETA, 640), (COL_SPEED, 560),
                       (COL_INDEX, 460))

SUMMARY_INTERVAL_MS = 100


def safe_folder_name(name: str) -> str:
    """Make a playlist title usable as a folder name on every platform."""
    cleaned = _INVALID_PATH_CHARS.sub("_", name).strip(" .")
    return cleaned[:120] or "Playlist"


class PlaylistTab(QWidget):
    """Downloads playlist items concurrently, up to the user's parallel limit."""

    log_message = Signal(str)
    busy_changed = Signal(bool)
    status_message = Signal(str)
    toast = Signal(object)  # ToastSpec
    download_completed = Signal(object)  # HistoryEntry

    def __init__(self, settings: Settings, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._pool = DownloadPool(max_parallel=settings.max_parallel)
        self._meta_pool = QThreadPool()
        self._model = PlaylistModel(self)
        self._model.set_palette(palette)
        self._proxy = QSortFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterKeyColumn(COL_TITLE)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setDynamicSortFilter(False)
        self._delegate = ProgressDelegate(palette, self)
        self._playlist_title = ""
        self._running = False
        self._paused_all = False
        self._remaining = 0
        self._run_tasks: list[DownloadTask] = []
        self._run_preset_label = ""
        self._fetch_worker: PlaylistFetchWorker | None = None

        # Progress arrives from up to 8 workers ~8x a second each; recomputing
        # the summary on every one is wasted work. Coalesce into one tick.
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(SUMMARY_INTERVAL_MS)
        self._summary_timer.timeout.connect(self._update_summary)

        self._build_ui()
        # Ticking a box changes the "n of m selected" line; coalesced like progress.
        self._model.dataChanged.connect(lambda *_: self._schedule_summary())
        self._set_running(False)
        self._update_summary()

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        outer.addWidget(self._build_source_card())
        outer.addWidget(self._build_options_card())
        outer.addWidget(self._build_queue_card(), 1)

    def _build_source_card(self) -> Card:
        card = Card("Playlist link", subtitle="Every video is listed first, so you can pick "
                    "exactly what to download.")
        row = QHBoxLayout()
        row.setSpacing(8)

        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("UrlField")
        self.url_edit.setPlaceholderText("https://www.youtube.com/playlist?list=…")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setMinimumWidth(60)
        self.url_edit.returnPressed.connect(self.fetch_playlist)

        self.paste_button = button(icon="paste", kind="IconButton",
                                   tooltip="Paste a link from the clipboard")
        self.paste_button.clicked.connect(self._paste)

        self.fetch_button = button("Fetch", icon="search")
        self.fetch_button.clicked.connect(self.fetch_playlist)

        row.addWidget(self.url_edit, 1)
        row.addWidget(self.paste_button)
        row.addWidget(self.fetch_button)
        card.add_layout(row)
        return card

    def _build_options_card(self) -> Card:
        card = Card("Options")

        first = ResponsiveRow(spacing=12)
        self.quality_combo = QualityCombo()
        self.quality_combo.setCurrentText(self._settings.quality)
        self.quality_combo.currentTextChanged.connect(self._on_quality_changed)
        self.quality_combo.setMinimumWidth(200)

        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(MIN_PARALLEL, MAX_PARALLEL)
        self.parallel_spin.setValue(self._settings.max_parallel)
        self.parallel_spin.setMinimumWidth(80)
        self.parallel_spin.setToolTip(
            "How many videos download at the same time.\n"
            "Higher is faster on a fast connection; too high can get you rate-limited."
        )
        self.parallel_spin.valueChanged.connect(self._on_parallel_changed)

        folder = QWidget()
        folder_row = QHBoxLayout(folder)
        folder_row.setContentsMargins(0, 0, 0, 0)
        folder_row.setSpacing(8)
        self.path_edit = QLineEdit(self._settings.download_dir)
        self.path_edit.setObjectName("PathField")
        self.path_edit.setReadOnly(True)
        self.path_edit.setMinimumWidth(60)
        self.browse_button = button(icon="folder", kind="IconButton",
                                    tooltip="Choose download folder")
        self.browse_button.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.path_edit, 1)
        folder_row.addWidget(self.browse_button)

        first.add_field("Quality", self.quality_combo)
        first.add_field("At once", self.parallel_spin)
        first.add_field("Save to", folder, 1)
        card.add(first)

        self.subfolder_check = ToggleSwitch("Put videos in a folder named after the playlist")
        self.subfolder_check.setChecked(self._settings.playlist_subfolder)
        self.subfolder_check.toggled.connect(self._on_subfolder_toggled)
        card.add(self.subfolder_check)

        actions = ResponsiveRow(spacing=8)
        self.download_button = button("Download selected", icon="download", kind="Primary")
        self.download_button.setMinimumWidth(170)
        self.download_button.clicked.connect(self.start_downloads)

        self.pause_button = button("Pause all", icon="pause",
                                   tooltip="Pause every download in this run (Ctrl+Shift+P)")
        self.pause_button.setMinimumWidth(124)
        self.pause_button.clicked.connect(self.toggle_pause)

        self.cancel_button = button("Cancel all", icon="stop")
        self.cancel_button.clicked.connect(self.cancel_all)

        self.retry_button = button("Retry failed", icon="retry")
        self.retry_button.setToolTip("Download again every video that failed or was cancelled")
        self.retry_button.clicked.connect(self.retry_failed)

        self.open_folder_button = button("Open folder", icon="open", kind="Ghost")
        self.open_folder_button.clicked.connect(self._open_folder)

        actions.add(self.download_button)
        actions.add(self.pause_button)
        actions.add(self.cancel_button)
        actions.add(self.retry_button)
        actions.add_stretch(1)
        actions.add(self.open_folder_button)
        card.add(actions)
        return card

    def _build_queue_card(self) -> Card:
        card = Card()

        header = ResponsiveRow(spacing=10)
        titles = QWidget()
        title_col = QVBoxLayout(titles)
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.queue_title = QLabel("No playlist loaded")
        self.queue_title.setObjectName("SectionTitle")
        self.queue_title.setMinimumWidth(10)
        self.summary_label = QLabel()
        self.summary_label.setObjectName("Faint")
        title_col.addWidget(self.queue_title)
        title_col.addWidget(self.summary_label)

        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("SearchField")
        self.filter_edit.setPlaceholderText("Filter videos")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMinimumWidth(120)
        self.filter_edit.setMaximumWidth(260)
        self.filter_edit.addAction(
            icons.icon("search", "#8a93a3", 16), QLineEdit.ActionPosition.LeadingPosition
        )
        self.filter_edit.textChanged.connect(self._on_filter_changed)

        self.select_all_button = button(icon="select-all", kind="Ghost",
                                        tooltip="Select every video")
        self.select_all_button.clicked.connect(lambda: self._set_all_selected(True))
        self.select_none_button = button(icon="select-none", kind="Ghost",
                                         tooltip="Clear the selection")
        self.select_none_button.clicked.connect(lambda: self._set_all_selected(False))

        tools = QWidget()
        tools_row = QHBoxLayout(tools)
        tools_row.setContentsMargins(0, 0, 0, 0)
        tools_row.setSpacing(4)
        tools_row.addWidget(self.filter_edit, 1)
        tools_row.addWidget(self.select_all_button)
        tools_row.addWidget(self.select_none_button)

        header.add(titles, 1)
        header.add(tools)
        card.add(header)

        self.table = QTableView()
        self.table.setObjectName("Queue")
        self.table.setMinimumHeight(240)
        self.table.setModel(self._proxy)
        self.table.setItemDelegateForColumn(COL_PROGRESS, self._delegate)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.installEventFilter(self)
        SmoothScroller(self.table)

        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        header_view.setHighlightSections(False)
        header_view.setMinimumSectionSize(30)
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
            self.table.setColumnWidth(column, width)
        card.body().addWidget(self.table, 1)

        self.overall_progress = AnimatedProgressBar()
        card.add(self.overall_progress)
        return card

    # ------------------------------------------------------------------
    # responsiveness
    # ------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.table and event.type() == QEvent.Type.Resize:
            width = event.size().width()
            for column, min_width in _RESPONSIVE_COLUMNS:
                self.table.setColumnHidden(column, width < min_width)
            self.table.setColumnWidth(COL_PROGRESS, 150 if width >= 560 else 110)
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def apply_palette(self, palette: Palette) -> None:
        self._model.set_palette(palette)
        self._delegate.set_palette(palette)
        self.filter_edit.actions()[0].setIcon(icons.icon("search", palette.text_faint, 16))
        self.table.viewport().update()

    def _paste(self) -> None:
        text = QGuiApplication.clipboard().text().strip()
        if text:
            self.url_edit.setText(text)

    def _on_quality_changed(self, label: str) -> None:
        self._settings.quality = label

    def set_quality(self, label: str) -> None:
        if not self._running:
            self.quality_combo.setCurrentText(label)

    def set_parallel(self, value: int) -> None:
        if value != self.parallel_spin.value():
            self.parallel_spin.setValue(value)

    def _on_parallel_changed(self, value: int) -> None:
        self._settings.max_parallel = value
        self._pool.set_max_parallel(value)
        if self._running:
            self.status_message.emit(f"Now downloading up to {value} at once.")

    def _on_subfolder_toggled(self, checked: bool) -> None:
        self._settings.playlist_subfolder = checked

    def _on_filter_changed(self, text: str) -> None:
        self._proxy.setFilterFixedString(text.strip())

    def _set_all_selected(self, selected: bool) -> None:
        self._model.set_all_selected(selected)
        self._schedule_summary()

    def _choose_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        folder = QFileDialog.getExistingDirectory(
            self, "Choose download folder", self.path_edit.text()
        )
        if folder:
            self.path_edit.setText(folder)
            self._settings.download_dir = folder

    def set_download_dir(self, folder: str) -> None:
        # The pages mirror each other; bail out early or they ping-pong.
        if folder and folder != self.path_edit.text():
            self.path_edit.setText(folder)

    def _destination(self) -> Path:
        base = Path(self.path_edit.text())
        if self.subfolder_check.isChecked() and self._playlist_title:
            return base / safe_folder_name(self._playlist_title)
        return base

    def _open_folder(self) -> None:
        target = self._destination()
        if not target.is_dir():
            target = Path(self.path_edit.text())
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    @property
    def is_busy(self) -> bool:
        return self._running

    def _retryable(self) -> list[DownloadTask]:
        return [t for t in self._model.tasks
                if t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED)]

    def _set_running(self, running: bool) -> None:
        self._running = running
        has_tasks = bool(self._model.tasks)
        self.download_button.setEnabled(not running and has_tasks)
        self.cancel_button.setEnabled(running)
        self.pause_button.setEnabled(running)
        if not running:
            self._paused_all = False
            self._show_paused(False)
        self.retry_button.setEnabled(not running and bool(self._retryable()))
        self.fetch_button.setEnabled(not running)
        self.url_edit.setReadOnly(running)
        self.quality_combo.setEnabled(not running)
        self.browse_button.setEnabled(not running)
        self.subfolder_check.setEnabled(not running)
        self.select_all_button.setEnabled(not running and has_tasks)
        self.select_none_button.setEnabled(not running and has_tasks)
        self.busy_changed.emit(running)

    def _schedule_summary(self) -> None:
        if not self._summary_timer.isActive():
            self._summary_timer.start()

    def _update_summary(self) -> None:
        tasks = self._model.tasks
        if not tasks:
            self.summary_label.setText("Fetch a playlist to see its videos here.")
            self.overall_progress.set_percent(0, animate=False)
            return
        counts: dict[TaskStatus, int] = {}
        selected = 0
        for t in tasks:
            counts[t.status] = counts.get(t.status, 0) + 1
            selected += t.selected
        done = counts.get(TaskStatus.COMPLETED, 0)
        failed = counts.get(TaskStatus.FAILED, 0)
        cancelled = counts.get(TaskStatus.CANCELLED, 0)
        active = sum(n for s, n in counts.items() if s.is_active)
        paused = counts.get(TaskStatus.PAUSED, 0)

        parts = [f"{selected} of {len(tasks)} selected", f"{done} done"]
        if active:
            parts.append(f"{active} downloading")
        if paused:
            parts.append(f"{paused} paused")
        if failed:
            parts.append(f"{failed} failed")
        if cancelled:
            parts.append(f"{cancelled} cancelled")
        self.summary_label.setText("  ·  ".join(parts))

        # Measure the bar against the videos in this run, not every row loaded:
        # picking 2 of 100 videos should still be able to reach 100%.
        tracked = self._run_tasks or [t for t in tasks if t.selected] or tasks
        total_percent = sum(
            100.0 if t.status is TaskStatus.COMPLETED else t.progress.percent for t in tracked
        )
        self.overall_progress.set_percent(total_percent / len(tracked))

    def open_url(self, url: str, fetch: bool = True) -> None:
        """Load a link from elsewhere (drag-and-drop, clipboard) and fetch it."""
        if self._running:
            self.toast.emit(ToastSpec("warning", "Downloads are running",
                                      "Finish or cancel them before loading another playlist."))
            return
        self.url_edit.setText(url)
        if fetch:
            self.fetch_playlist()

    # ------------------------------------------------------------------
    # fetching
    # ------------------------------------------------------------------
    @Slot()
    def fetch_playlist(self) -> None:
        url = self.url_edit.text().strip()
        if not url:
            self.toast.emit(ToastSpec("warning", "No link yet", "Paste a playlist link first."))
            self.url_edit.setFocus()
            return
        if not looks_like_url(url):
            self.toast.emit(ToastSpec("warning", "That isn't a link",
                                      "It should start with http:// or https://."))
            self.url_edit.setFocus()
            return

        self.fetch_button.setEnabled(False)
        self.fetch_button.setText("Fetching…")
        self.queue_title.setText("Fetching playlist…")
        self.overall_progress.set_tone("accent")
        self.overall_progress.set_busy(True)
        self.status_message.emit("Fetching playlist contents…")

        worker = PlaylistFetchWorker(url)
        worker.signals.ready.connect(self._on_playlist_ready)
        worker.signals.failed.connect(self._on_playlist_failed)
        worker.signals.message.connect(self.log_message)
        self._fetch_worker = worker
        self._meta_pool.start(worker)

    def _fetch_done(self) -> None:
        self.fetch_button.setText("Fetch")
        self.fetch_button.setEnabled(not self._running)
        self.overall_progress.set_busy(False)

    @Slot(str, object)
    def _on_playlist_ready(self, title: str, tasks: list[DownloadTask]) -> None:
        self._fetch_done()
        self._playlist_title = title
        self._run_tasks = []
        self._model.set_tasks(tasks)
        self.filter_edit.clear()
        self.queue_title.setText(f"{elide(title, 60)}  ·  {len(tasks)} videos")
        self.queue_title.setToolTip(title)
        self._set_running(False)
        self._update_summary()
        self.status_message.emit(f"Loaded {len(tasks)} videos.")
        self.log_message.emit(f"Playlist '{title}' resolved with {len(tasks)} videos.")

    @Slot(str)
    def _on_playlist_failed(self, error: str) -> None:
        self._fetch_done()
        self.queue_title.setText("No playlist loaded")
        self.status_message.emit("Could not read that playlist.")
        self.log_message.emit(f"Playlist error: {error}")
        self.toast.emit(ToastSpec("error", "Could not read that playlist", elide(error, 220)))

    # ------------------------------------------------------------------
    # downloading
    # ------------------------------------------------------------------
    @Slot()
    def start_downloads(self) -> None:
        pending = self._model.pending_tasks()
        if not pending:
            self.toast.emit(ToastSpec("info", "Nothing to download",
                                      "Tick at least one video that has not finished yet."))
            return
        self._run(pending)

    @Slot()
    def retry_failed(self) -> None:
        retry = self._retryable()
        if not retry:
            return
        for task in retry:
            task.selected = True
        self._model.refresh_checks()
        self._run(retry)

    def _run(self, pending: list[DownloadTask]) -> None:
        if not self.path_edit.text():
            self.toast.emit(
                ToastSpec("warning", "No folder", "Choose where to save the downloads.")
            )
            return

        destination = self._destination()
        preset = preset_by_label(self.quality_combo.currentText())
        self._run_preset_label = preset.label
        pending_ids = {t.task_id for t in pending}
        self._model.reset_pending(only=pending_ids)
        self._run_tasks = list(pending)
        self._remaining = len(pending)
        self._pool.set_max_parallel(self.parallel_spin.value())
        self._set_running(True)
        self.status_message.emit(
            f"Downloading {len(pending)} videos, {self.parallel_spin.value()} at a time…"
        )
        self.log_message.emit(
            f"Queued {len(pending)} videos into {destination} "
            f"[{preset.label}, parallel={self.parallel_spin.value()}]"
        )

        numbered = self.subfolder_check.isChecked()
        extras = self._settings.download_extras()
        for task in pending:
            # Each item is downloaded on its own, so yt-dlp cannot fill in
            # %(playlist_index)s -- bake the position we resolved into the name.
            template = (
                f"{task.index:03d} - %(title)s.%(ext)s" if numbered else "%(title)s.%(ext)s"
            )
            worker = DownloadWorker(
                task, destination, preset, output_template=template, extras=extras
            )
            worker.signals.started.connect(self._on_task_started)
            worker.signals.progress.connect(self._on_task_progress)
            worker.signals.finished.connect(self._on_task_finished)
            worker.signals.failed.connect(self._on_task_failed)
            worker.signals.cancelled.connect(self._on_task_cancelled)
            worker.signals.message.connect(self._on_task_message)
            self._pool.submit(worker)
        self._update_summary()

    @property
    def is_paused(self) -> bool:
        return self._running and self._paused_all

    def _show_paused(self, paused: bool) -> None:
        self.pause_button.setText("Resume all" if paused else "Pause all")
        icons.bind(self.pause_button, "play" if paused else "pause", "text_muted", 16)

    @Slot()
    def toggle_pause(self) -> None:
        """Pause every download in the run (queued ones wait too), or resume them."""
        if not self._running:
            return
        self._paused_all = not self._paused_all
        if self._paused_all:
            self._pool.pause_all()
            self.overall_progress.set_tone("warning")
            self.status_message.emit("Downloads paused.")
            self.log_message.emit("Paused all downloads.")
        else:
            self._pool.resume_all()
            for task in self._run_tasks:
                self._mark_resumed(task)
            self.overall_progress.set_tone("accent")
            self.status_message.emit("Resuming downloads…")
            self.log_message.emit("Resumed all downloads.")
        self._show_paused(self._paused_all)
        self._schedule_summary()

    def _mark_resumed(self, task: DownloadTask) -> None:
        if task.status is TaskStatus.PAUSED:
            self._model.set_status(task.task_id, TaskStatus.DOWNLOADING)

    def _pause_task(self, task: DownloadTask) -> None:
        self._pool.pause(task.task_id)
        self.log_message.emit(f"[{task.index}] Paused.")

    def _resume_task(self, task: DownloadTask) -> None:
        self._pool.resume(task.task_id)
        self._mark_resumed(task)
        self.log_message.emit(f"[{task.index}] Resumed.")
        # Resuming one video out of a paused run means the run is no longer all-paused.
        if self._paused_all:
            self._paused_all = False
            self._show_paused(False)
            self.overall_progress.set_tone("accent")

    @Slot()
    def cancel_all(self) -> None:
        self._pool.cancel_all()
        self.status_message.emit("Cancelling remaining downloads…")
        self.log_message.emit("Cancel requested for all queued downloads.")

    @Slot(int)
    def _on_task_started(self, task_id: int) -> None:
        self._model.set_status(task_id, TaskStatus.FETCHING)
        self._schedule_summary()

    @Slot(int, object)
    def _on_task_progress(self, task_id: int, progress: Progress) -> None:
        if progress.status is TaskStatus.DOWNLOADING and self._pool.is_paused(task_id):
            return  # a last update raced the pause; keep the row on "Paused"
        self._model.update_progress(task_id, progress)
        self._schedule_summary()

    @Slot(int, str)
    def _on_task_message(self, task_id: int, line: str) -> None:
        task = self._model.task_by_id(task_id)
        prefix = f"[{task.index}] " if task else ""
        self.log_message.emit(f"{prefix}{line}")

    @Slot(int, str)
    def _on_task_finished(self, task_id: int, path: str) -> None:
        task = self._model.task_by_id(task_id)
        if task is not None:
            task.output_path = path
            size = task.progress.total_bytes
            if path and Path(path).is_file():
                size = Path(path).stat().st_size
            self.download_completed.emit(
                HistoryEntry(
                    title=task.display_title,
                    url=task.url,
                    path=path,
                    quality=self._run_preset_label,
                    size_bytes=size,
                )
            )
        self._model.set_status(task_id, TaskStatus.COMPLETED)
        self.log_message.emit(f"Completed: {path}")
        self._task_done(task_id)

    @Slot(int, str)
    def _on_task_failed(self, task_id: int, error: str) -> None:
        self._model.set_status(task_id, TaskStatus.FAILED, error)
        self.log_message.emit(f"Failed: {error}")
        self._task_done(task_id)

    @Slot(int)
    def _on_task_cancelled(self, task_id: int) -> None:
        self._model.set_status(task_id, TaskStatus.CANCELLED)
        self._task_done(task_id)

    def _task_done(self, task_id: int) -> None:
        self._pool.release(task_id)
        self._remaining = max(0, self._remaining - 1)
        self._schedule_summary()
        if self._remaining == 0:
            self._on_all_done()

    def _on_all_done(self) -> None:
        self._set_running(False)
        self._update_summary()
        run = self._run_tasks
        done = sum(1 for t in run if t.status is TaskStatus.COMPLETED)
        failed = sum(1 for t in run if t.status is TaskStatus.FAILED)
        cancelled = sum(1 for t in run if t.status is TaskStatus.CANCELLED)
        summary = f"{done} downloaded"
        if failed:
            summary += f", {failed} failed"
        if cancelled:
            summary += f", {cancelled} cancelled"
        self.status_message.emit(summary)
        self.log_message.emit(f"Playlist run finished — {summary}.")
        self.overall_progress.set_tone("success" if not failed else "warning")
        kind = "success" if not failed and not cancelled else "warning"
        folder = str(self._destination())
        self.toast.emit(
            ToastSpec(
                kind,
                "Playlist finished",
                summary + ".",
                action_text="Retry failed" if failed else "Open folder",
                action=self.retry_failed if failed
                else lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
            )
        )

    # ------------------------------------------------------------------
    # row context menu
    # ------------------------------------------------------------------
    def _task_at_proxy(self, index) -> DownloadTask | None:
        if not index.isValid():
            return None
        return self._model.task_at(self._proxy.mapToSource(index).row())

    def _show_context_menu(self, position) -> None:
        task = self._task_at_proxy(self.table.indexAt(position))
        if task is None:
            return

        menu = make_menu(self)
        colour = theme.current().text_muted
        if task.status.is_running or (task.status is TaskStatus.QUEUED and self._running):
            if self._pool.is_paused(task.task_id):
                menu.addAction(icons.icon("play", colour, 16), "Resume this download",
                               lambda: self._resume_task(task))
            else:
                menu.addAction(icons.icon("pause", colour, 16), "Pause this download",
                               lambda: self._pause_task(task))
            menu.addAction(icons.icon("stop", colour, 16), "Cancel this download",
                           lambda: self._pool.cancel(task.task_id))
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
        menu.exec(self.table.viewport().mapToGlobal(position))

    def shutdown(self) -> None:
        self._pool.cancel_all()
        self._pool.wait_for_done(3000)
