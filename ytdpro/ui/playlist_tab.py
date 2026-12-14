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
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.formats import preset_by_label
from ..core.history import HistoryEntry
from ..core.tasks import DownloadTask, TaskStatus
from ..core.workers import DownloadPool, PlaylistFetchWorker
from ..settings import MAX_PARALLEL, MIN_PARALLEL, Settings
from . import icons
from .common import Card, button, elide, looks_like_url
from .effects import AnimatedProgressBar, ToastSpec
from .playlist_model import COL_TITLE, PlaylistModel, ProgressDelegate
from .quality import QualityCombo
from .queue import QueueController, QueueItem, fit_columns, make_queue_table, queue_menu
from .theme import Palette
from .widgets import ResponsiveRow, ToggleSwitch

_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

SUMMARY_INTERVAL_MS = 100


def safe_folder_name(name: str) -> str:
    """Make a playlist title usable as a folder name on every platform."""
    cleaned = _INVALID_PATH_CHARS.sub("_", name).strip(" .")
    return cleaned[:120] or "Playlist"


class PlaylistTab(QWidget):
    """Lists playlists' videos and queues the ticked ones into the shared pool.

    More playlists can be fetched while a run is going: their videos are added to
    the list (and, if asked, to the queue) instead of replacing it.
    """

    log_message = Signal(str)
    busy_changed = Signal(bool)
    status_message = Signal(str)
    toast = Signal(object)  # ToastSpec
    download_completed = Signal(object)  # HistoryEntry
    parallel_changed = Signal(int)

    def __init__(self, settings: Settings, palette: Palette, pool: DownloadPool | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._pool = pool or DownloadPool(max_parallel=settings.max_parallel)
        self._meta_pool = QThreadPool()
        self._model = PlaylistModel(self)
        self._model.set_palette(palette)
        self._proxy = QSortFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterKeyColumn(COL_TITLE)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setDynamicSortFilter(False)
        self._delegate = ProgressDelegate(palette, self)
        self._playlists: list[str] = []
        self._last_playlist = ""
        self._fetch_queue: list[tuple[str, bool]] = []  # (url, download once fetched)
        self._fetch_worker: PlaylistFetchWorker | None = None
        self._queue = QueueController(self._pool, self._model,
                                      label=lambda t: str(t.index), parent=self)
        self._queue.changed.connect(self._schedule_summary)
        self._queue.busy_changed.connect(self._on_busy_changed)
        self._queue.log.connect(self.log_message)
        self._queue.completed.connect(self._on_task_completed)
        self._queue.run_finished.connect(self._on_all_done)

        # Progress arrives from up to 8 workers ~8x a second each; recomputing
        # the summary on every one is wasted work. Coalesce into one tick.
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(SUMMARY_INTERVAL_MS)
        self._summary_timer.timeout.connect(self._update_summary)

        self._build_ui()
        # Ticking a box changes the "n of m selected" line; coalesced like progress.
        self._model.dataChanged.connect(lambda *_: self._schedule_summary())
        self._refresh_controls()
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
                    "exactly what to download. Fetch more playlists any time: they are "
                    "added to the list.")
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
            "How many videos download at the same time, across the Video and Playlist pages.\n"
            "Anything beyond this waits in the queue. Higher is faster on a fast connection;\n"
            "too high can get you rate-limited."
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

        self.subfolder_check = ToggleSwitch("Put videos in a folder named after their playlist")
        self.subfolder_check.setChecked(self._settings.playlist_subfolder)
        self.subfolder_check.toggled.connect(self._on_subfolder_toggled)
        card.add(self.subfolder_check)

        actions = ResponsiveRow(spacing=8)
        self.download_button = button("Download selected", icon="download", kind="Primary")
        self.download_button.setMinimumWidth(170)
        self.download_button.setToolTip("Queue every ticked video that is not downloaded or "
                                        "already queued")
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
        self.clear_button = button(icon="trash", kind="Ghost",
                                   tooltip="Remove everything that is not downloading "
                                           "from the list")
        self.clear_button.clicked.connect(self.clear_list)

        tools = QWidget()
        tools_row = QHBoxLayout(tools)
        tools_row.setContentsMargins(0, 0, 0, 0)
        tools_row.setSpacing(4)
        tools_row.addWidget(self.filter_edit, 1)
        tools_row.addWidget(self.select_all_button)
        tools_row.addWidget(self.select_none_button)
        tools_row.addWidget(self.clear_button)

        header.add(titles, 1)
        header.add(tools)
        card.add(header)

        self.table = make_queue_table(self._proxy, self._delegate)
        self.table.setMinimumHeight(240)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.installEventFilter(self)
        card.body().addWidget(self.table, 1)

        self.overall_progress = AnimatedProgressBar()
        card.add(self.overall_progress)
        return card

    # ------------------------------------------------------------------
    # responsiveness
    # ------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.table and event.type() == QEvent.Type.Resize:
            fit_columns(self.table, event.size().width())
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
        self.quality_combo.setCurrentText(label)

    def set_parallel(self, value: int) -> None:
        if value != self.parallel_spin.value():
            self.parallel_spin.blockSignals(True)
            self.parallel_spin.setValue(value)
            self.parallel_spin.blockSignals(False)

    def _on_parallel_changed(self, value: int) -> None:
        self._settings.max_parallel = value
        self._pool.set_max_parallel(value)
        self.parallel_changed.emit(value)
        if self._queue.busy:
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

    def _destination(self, playlist: str | None = None) -> Path:
        base = Path(self.path_edit.text())
        playlist = self._last_playlist if playlist is None else playlist
        if self.subfolder_check.isChecked() and playlist:
            return base / safe_folder_name(playlist)
        return base

    def _open_folder(self) -> None:
        target = self._destination()
        if not target.is_dir():
            target = Path(self.path_edit.text())
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    @property
    def is_busy(self) -> bool:
        return self._queue.busy

    def _retryable(self) -> list[DownloadTask]:
        return [t for t in self._model.tasks
                if t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED)
                and not self._queue.in_flight(t.task_id)]

    def _refresh_controls(self) -> None:
        busy = self._queue.busy
        has_tasks = bool(self._model.tasks)
        self.download_button.setEnabled(has_tasks)
        self.cancel_button.setEnabled(busy)
        self.pause_button.setEnabled(busy)
        self._show_paused(self._queue.all_paused)
        self.retry_button.setEnabled(bool(self._retryable()))
        self.select_all_button.setEnabled(has_tasks)
        self.select_none_button.setEnabled(has_tasks)
        self.clear_button.setEnabled(
            any(not self._queue.in_flight(t.task_id) for t in self._model.tasks)
        )

    def _on_busy_changed(self, busy: bool) -> None:
        self._refresh_controls()
        self.busy_changed.emit(busy)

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
        queued = sum(1 for t in tasks if t.status is TaskStatus.QUEUED
                     and self._queue.in_flight(t.task_id))
        if queued:
            parts.insert(2, f"{queued} queued")
        self.summary_label.setText("  ·  ".join(parts))
        self._refresh_controls()

        # Measure the bar against the videos in this run, not every row loaded:
        # picking 2 of 100 videos should still be able to reach 100%.
        tracked = self._queue.run_tasks or [t for t in tasks if t.selected] or tasks
        total_percent = sum(
            100.0 if t.status is TaskStatus.COMPLETED else t.progress.percent for t in tracked
        )
        self.overall_progress.set_percent(total_percent / len(tracked))

    def open_url(self, url: str, fetch: bool = True, download: bool = False) -> None:
        """Load a link from elsewhere (drag-and-drop, clipboard, the Video page).

        With ``download`` every video of the playlist is queued once it is fetched.
        """
        if not fetch:
            self.url_edit.setText(url)
            return
        self._request_fetch(url, download)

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
        self._request_fetch(url, False)

    def _request_fetch(self, url: str, download: bool) -> None:
        """Fetch playlists one after another; links that arrive meanwhile wait."""
        self._fetch_queue.append((url, download))
        if self._fetch_worker is None:
            self._fetch_next()
        else:
            self.status_message.emit("Playlist will be fetched after the current one.")

    def _fetch_next(self) -> None:
        if not self._fetch_queue:
            return
        url, download = self._fetch_queue.pop(0)
        self.url_edit.setText(url)
        self.fetch_button.setEnabled(False)
        self.fetch_button.setText("Fetching…")
        if not self._model.tasks:
            self.queue_title.setText("Fetching playlist…")
        if not self._queue.busy:
            self.overall_progress.set_tone("accent")
            self.overall_progress.set_busy(True)
        self.status_message.emit("Fetching playlist contents…")

        worker = PlaylistFetchWorker(url)
        worker.signals.ready.connect(
            lambda title, tasks, download=download: self._on_playlist_ready(title, tasks,
                                                                            download)
        )
        worker.signals.failed.connect(self._on_playlist_failed)
        worker.signals.message.connect(self.log_message)
        self._fetch_worker = worker
        self._meta_pool.start(worker)

    def _fetch_done(self) -> None:
        self._fetch_worker = None
        self.fetch_button.setText("Fetch")
        self.fetch_button.setEnabled(True)
        self.overall_progress.set_busy(False)
        QTimer.singleShot(0, self._fetch_next)

    def _update_queue_title(self) -> None:
        count = len(self._model.tasks)
        if not count:
            self.queue_title.setText("No playlist loaded")
            self.queue_title.setToolTip("")
        elif len(self._playlists) == 1:
            title = self._playlists[0]
            self.queue_title.setText(f"{elide(title, 60)}  ·  {count} videos")
            self.queue_title.setToolTip(title)
        else:
            self.queue_title.setText(f"{len(self._playlists)} playlists  ·  {count} videos")
            self.queue_title.setToolTip("\n".join(self._playlists))

    def _on_playlist_ready(self, title: str, tasks: list[DownloadTask],
                           download: bool = False) -> None:
        self._fetch_done()
        fresh = [t for t in tasks if not self._model.has_url(t.url)]
        for task in fresh:
            task.playlist = title
        self._last_playlist = title
        if title not in self._playlists:
            self._playlists.append(title)
        self._model.append_tasks(fresh)
        self._update_queue_title()
        self._refresh_controls()
        self._update_summary()
        if len(fresh) == len(tasks):
            self.status_message.emit(f"Loaded {len(tasks)} videos.")
        else:
            self.status_message.emit(f"Added {len(fresh)} new videos "
                                     f"({len(tasks) - len(fresh)} were already listed).")
        self.log_message.emit(f"Playlist '{title}' resolved with {len(tasks)} videos.")
        if download and fresh:
            self._run(fresh)
        if self._fetch_queue or self._fetch_worker is not None:
            return
        if not download and self._queue.busy and fresh:
            self.toast.emit(ToastSpec("info", "Playlist added",
                                      f"{len(fresh)} videos listed. Tick them and press "
                                      "Download selected to queue them too."))

    @Slot(str)
    def _on_playlist_failed(self, error: str) -> None:
        self._fetch_done()
        self._update_queue_title()
        self.status_message.emit("Could not read that playlist.")
        self.log_message.emit(f"Playlist error: {error}")
        self.toast.emit(ToastSpec("error", "Could not read that playlist", elide(error, 220)))

    @Slot()
    def clear_list(self) -> None:
        """Drop every row that is not queued or downloading."""
        keep = [t for t in self._model.tasks if self._queue.in_flight(t.task_id)]
        self._model.remove_ids({t.task_id for t in self._model.tasks} - {t.task_id
                                                                        for t in keep})
        self._playlists = [p for p in self._playlists if any(t.playlist == p for t in keep)]
        self._update_queue_title()
        self._refresh_controls()
        self._update_summary()

    # ------------------------------------------------------------------
    # downloading
    # ------------------------------------------------------------------
    @Slot()
    def start_downloads(self) -> None:
        pending = [t for t in self._model.pending_tasks()
                   if not self._queue.in_flight(t.task_id)]
        if not pending:
            self.toast.emit(ToastSpec("info", "Nothing new to download",
                                      "Tick at least one video that is not downloaded "
                                      "or queued yet."))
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

        preset = preset_by_label(self.quality_combo.currentText())
        numbered = self.subfolder_check.isChecked()
        items = []
        for task in pending:
            # Each item is downloaded on its own, so yt-dlp cannot fill in
            # %(playlist_index)s -- bake the position we resolved into the name.
            template = (
                f"{task.index:03d} - %(title)s.%(ext)s" if numbered else "%(title)s.%(ext)s"
            )
            items.append(QueueItem(task, self._destination(task.playlist), preset, template))
        added = self._queue.enqueue(items, extras=self._settings.download_extras())
        slots = self._pool.max_parallel
        self.status_message.emit(
            f"Queued {added} videos, up to {slots} downloading at a time…"
        )
        self.log_message.emit(
            f"Queued {added} videos into {self._destination()} "
            f"[{preset.label}, parallel={slots}]"
        )
        self._refresh_controls()
        self._update_summary()

    @property
    def is_paused(self) -> bool:
        return self._queue.all_paused

    def _show_paused(self, paused: bool) -> None:
        self.pause_button.setText("Resume all" if paused else "Pause all")
        icons.bind(self.pause_button, "play" if paused else "pause", "text_muted", 16)

    @Slot()
    def toggle_pause(self) -> None:
        """Pause every playlist download (queued ones wait too), or resume them."""
        if not self._queue.busy:
            return
        paused = self._queue.toggle_pause()
        self.overall_progress.set_tone("warning" if paused else "accent")
        self.status_message.emit("Downloads paused." if paused else "Resuming downloads…")
        self.log_message.emit("Paused all downloads." if paused else "Resumed all downloads.")
        self._show_paused(paused)
        self._schedule_summary()

    @Slot()
    def cancel_all(self) -> None:
        self._queue.cancel_all()
        self.status_message.emit("Cancelling remaining downloads…")
        self.log_message.emit("Cancel requested for all queued downloads.")

    def _on_task_completed(self, task: DownloadTask, path: str) -> None:
        size = task.progress.total_bytes
        if path and Path(path).is_file():
            size = Path(path).stat().st_size
        self.download_completed.emit(
            HistoryEntry(
                title=task.display_title,
                url=task.url,
                path=path,
                quality=task.quality,
                size_bytes=size,
            )
        )

    def _on_all_done(self, run: list[DownloadTask]) -> None:
        self._refresh_controls()
        self._update_summary()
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
        menu = queue_menu(self, self._queue, task, retry=lambda t: self._run([t]))
        menu.exec(self.table.viewport().mapToGlobal(position))

    def shutdown(self) -> None:
        self._queue.cancel_all()
