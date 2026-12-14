"""The Video page: fetch a preview, pick a quality, queue one video or many."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.formats import preset_by_label
from ..core.history import HistoryEntry
from ..core.tasks import DownloadTask, TaskStatus, format_duration
from ..core.workers import DownloadPool, VideoInfoWorker
from ..settings import MAX_PARALLEL, MIN_PARALLEL, Settings
from . import icons
from .common import Card, StatRow, button, classify_url, elide, looks_like_url
from .effects import AnimatedProgressBar, ToastSpec, fade_in
from .playlist_model import COL_CHECK, COL_INDEX, PlaylistModel, ProgressDelegate
from .quality import QualityCombo
from .queue import (
    QueueController,
    QueueItem,
    fit_columns,
    make_queue_table,
    queue_menu,
    split_links,
    stat_values,
)
from .theme import Palette
from .widgets import ResponsiveRow, RoundedImage

THUMB_W, THUMB_H = 192, 108
SUMMARY_INTERVAL_MS = 100
# Single videos start ahead of a long playlist backlog in the shared queue.
VIDEO_PRIORITY = 1
_HIDDEN_COLUMNS = (COL_CHECK, COL_INDEX)


class SingleVideoTab(QWidget):
    """Queues videos into the app-wide download pool, any number at a time."""

    log_message = Signal(str)
    busy_changed = Signal(bool)
    status_message = Signal(str)
    toast = Signal(object)  # ToastSpec
    download_completed = Signal(object)  # HistoryEntry
    playlist_requested = Signal(str)  # a playlist link pasted here: hand it over
    parallel_changed = Signal(int)

    def __init__(self, settings: Settings, palette: Palette, pool: DownloadPool | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._pool = pool or DownloadPool(max_parallel=settings.max_parallel)
        self._meta_pool = QThreadPool()
        self._network = QNetworkAccessManager(self)
        self._info_worker: VideoInfoWorker | None = None
        self._info: dict = {}
        self._info_url = ""

        self._model = PlaylistModel(self)
        self._model.set_palette(palette)
        self._delegate = ProgressDelegate(palette, self)
        self._queue = QueueController(self._pool, self._model, priority=VIDEO_PRIORITY,
                                      parent=self)
        self._queue.changed.connect(self._schedule_summary)
        self._queue.busy_changed.connect(self._on_busy_changed)
        self._queue.log.connect(self.log_message)
        self._queue.completed.connect(self._on_completed)
        self._queue.failed.connect(self._on_failed)
        self._queue.run_finished.connect(self._on_run_finished)

        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(SUMMARY_INTERVAL_MS)
        self._summary_timer.timeout.connect(self._update_summary)

        self._build_ui()
        self._refresh_controls()
        self._update_summary()

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        outer.addWidget(self._build_url_card())
        outer.addWidget(self._build_preview_card())
        outer.addWidget(self._build_download_card())
        outer.addWidget(self._build_queue_card(), 1)
        # Takes up the slack while the queue is hidden, so the cards above keep
        # their natural height instead of stretching.
        outer.addStretch(1)
        self._outer = outer

    def _build_url_card(self) -> Card:
        card = Card("Video links", subtitle="Paste one link or several (separated by spaces or "
                    "new lines), or drop one anywhere on the window.")
        row = QHBoxLayout()
        row.setSpacing(8)

        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("UrlField")
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=…")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setMinimumWidth(60)
        self.url_edit.returnPressed.connect(self._on_return)
        self.url_edit.textChanged.connect(self._on_links_changed)

        self.paste_button = button(icon="paste", kind="IconButton",
                                   tooltip="Paste links from the clipboard")
        self.paste_button.clicked.connect(self._paste)

        self.fetch_button = button("Fetch", icon="search",
                                   tooltip="Look up the video's title, length and qualities")
        self.fetch_button.clicked.connect(self.fetch_info)

        row.addWidget(self.url_edit, 1)
        row.addWidget(self.paste_button)
        row.addWidget(self.fetch_button)
        card.add_layout(row)

        self.links_hint = QLabel()
        self.links_hint.setObjectName("Faint")
        self.links_hint.setWordWrap(True)
        self.links_hint.setVisible(False)
        card.add(self.links_hint)
        return card

    def _build_preview_card(self) -> Card:
        self.preview_card = Card()
        self.preview_card.setVisible(False)

        self.preview_row = ResponsiveRow(spacing=16, min_breakpoint=430)
        self.thumbnail = RoundedImage(THUMB_W, THUMB_H, radius=12)

        details = QWidget()
        col = QVBoxLayout(details)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        self.video_title = QLabel()
        self.video_title.setObjectName("VideoTitle")
        self.video_title.setWordWrap(True)
        self.video_title.setMinimumWidth(10)
        self.video_meta = QLabel()
        self.video_meta.setObjectName("Muted")
        self.video_meta.setWordWrap(True)
        col.addWidget(self.video_title)
        col.addWidget(self.video_meta)
        col.addStretch(1)
        details.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        details.setMinimumWidth(10)

        self.preview_row.add(self.thumbnail)
        self.preview_row.add(details, 1)
        self.preview_card.add(self.preview_row)
        return self.preview_card

    def _build_download_card(self) -> Card:
        card = Card("Download")

        options = ResponsiveRow(spacing=12)
        self.quality_combo = QualityCombo()
        self.quality_combo.setCurrentText(self._settings.quality)
        self.quality_combo.currentTextChanged.connect(self._on_quality_changed)
        self.quality_combo.setMinimumWidth(210)

        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(MIN_PARALLEL, MAX_PARALLEL)
        self.parallel_spin.setValue(self._settings.max_parallel)
        self.parallel_spin.setMinimumWidth(80)
        self.parallel_spin.setToolTip(
            "How many videos download at the same time, across the Video and Playlist pages.\n"
            "Anything beyond this waits in the queue and starts as soon as a slot frees up."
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

        options.add_field("Quality", self.quality_combo)
        options.add_field("At once", self.parallel_spin)
        options.add_field("Save to", folder, 1)
        card.add(options)

        actions = ResponsiveRow(spacing=8, min_breakpoint=360)
        self.download_button = button("Download", icon="download", kind="Primary")
        self.download_button.setMinimumWidth(150)
        self.download_button.setToolTip(
            "Add the link(s) to the queue. Several can download at once."
        )
        self.download_button.clicked.connect(self.start_download)

        self.pause_button = button("Pause all", icon="pause",
                                   tooltip="Pause or resume every video download "
                                           "(Ctrl+Shift+P)")
        self.pause_button.setMinimumWidth(116)
        self.pause_button.clicked.connect(self.toggle_pause)

        self.cancel_button = button("Cancel all", icon="stop")
        self.cancel_button.clicked.connect(self.cancel_download)

        self.open_folder_button = button("Open folder", icon="open", kind="Ghost")
        self.open_folder_button.clicked.connect(self._open_folder)

        actions.add(self.download_button)
        actions.add(self.pause_button)
        actions.add(self.cancel_button)
        actions.add_stretch(1)
        actions.add(self.open_folder_button)
        card.add(actions)

        self.progress_bar = AnimatedProgressBar()
        card.add(self.progress_bar)

        self.stats = StatRow(("Status", "Size", "Speed", "ETA"))
        card.add(self.stats)
        return card

    def _build_queue_card(self) -> Card:
        self.queue_card = Card()
        header = ResponsiveRow(spacing=10)
        titles = QWidget()
        title_col = QVBoxLayout(titles)
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.queue_title = QLabel("Queue")
        self.queue_title.setObjectName("SectionTitle")
        self.summary_label = QLabel()
        self.summary_label.setObjectName("Faint")
        self.summary_label.setMinimumWidth(10)
        title_col.addWidget(self.queue_title)
        title_col.addWidget(self.summary_label)

        self.retry_button = button("Retry failed", icon="retry", kind="Ghost",
                                   tooltip="Download again every video that failed "
                                           "or was cancelled")
        self.retry_button.clicked.connect(self.retry_failed)
        self.clear_button = button("Clear finished", icon="trash", kind="Ghost",
                                   tooltip="Remove finished, failed and cancelled videos "
                                           "from the list")
        self.clear_button.clicked.connect(self.clear_finished)
        tools = QWidget()
        tools_row = QHBoxLayout(tools)
        tools_row.setContentsMargins(0, 0, 0, 0)
        tools_row.setSpacing(4)
        tools_row.addWidget(self.retry_button)
        tools_row.addWidget(self.clear_button)

        header.add(titles, 1)
        header.add(tools)
        self.queue_card.add(header)

        self.table = make_queue_table(self._model, self._delegate, hidden=_HIDDEN_COLUMNS)
        self.table.setMinimumHeight(170)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.installEventFilter(self)
        self.queue_card.body().addWidget(self.table, 1)
        self.queue_card.setVisible(False)
        return self.queue_card

    def _set_queue_visible(self, visible: bool) -> None:
        self.queue_card.setVisible(visible)
        self._outer.setStretch(self._outer.count() - 1, 0 if visible else 1)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.table and event.type() == QEvent.Type.Resize:
            fit_columns(self.table, event.size().width(), _HIDDEN_COLUMNS)
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def apply_palette(self, palette: Palette) -> None:
        self._model.set_palette(palette)
        self._delegate.set_palette(palette)
        self.table.viewport().update()

    def _paste(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_edit.setText(text)

    def _links(self) -> list[str]:
        return split_links(self.url_edit.text())

    def _on_links_changed(self, text: str) -> None:
        # Pasted lists keep their newlines in a QLineEdit; show them as spaces.
        if "\n" in text or "\r" in text or "\t" in text:
            flat = " ".join(text.split())
            self.url_edit.blockSignals(True)
            self.url_edit.setText(flat)
            self.url_edit.blockSignals(False)
            text = flat
        links = split_links(text)
        if len(links) > 1:
            playlists = sum(1 for u in links if classify_url(u) == "playlist")
            hint = f"{len(links)} links — Download adds them all to the queue."
            if playlists:
                hint += (f" {playlists} playlist link{'s' if playlists > 1 else ''} will be "
                         "sent to the Playlist page and downloaded there.")
            self.links_hint.setText(hint)
            self.links_hint.setVisible(True)
            self.download_button.setText(f"Download {len(links)}")
        else:
            self.links_hint.setVisible(False)
            self.download_button.setText("Download")

    def _on_return(self) -> None:
        if len(self._links()) > 1:
            self.start_download()
        else:
            self.fetch_info()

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

    def _choose_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        folder = QFileDialog.getExistingDirectory(
            self, "Choose download folder", self.path_edit.text()
        )
        if folder:
            self.path_edit.setText(folder)
            self._settings.download_dir = folder

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.path_edit.text()))

    def set_download_dir(self, folder: str) -> None:
        # The pages mirror each other; bail out early or they ping-pong.
        if folder and folder != self.path_edit.text():
            self.path_edit.setText(folder)

    @property
    def is_busy(self) -> bool:
        return self._queue.busy

    @property
    def is_paused(self) -> bool:
        return self._queue.all_paused

    def _warn(self, title: str, message: str) -> None:
        self.toast.emit(ToastSpec("warning", title, message))

    def _validated_links(self) -> list[str] | None:
        text = self.url_edit.text().strip()
        if not text:
            self._warn("No link yet", "Paste a YouTube video link first.")
            self.url_edit.setFocus()
            return None
        links = self._links()
        if not links or not all(looks_like_url(u) for u in links):
            self._warn("That isn't a link", "It should start with http:// or https://.")
            self.url_edit.setFocus()
            return None
        return links

    def open_url(self, url: str, fetch: bool = True) -> None:
        """Load a link from elsewhere (drag-and-drop, clipboard) and fetch it."""
        self.url_edit.setText(url)
        if fetch:
            self.fetch_info()

    def _refresh_controls(self) -> None:
        busy = self._queue.busy
        self.pause_button.setEnabled(busy)
        self.cancel_button.setEnabled(busy)
        paused = self._queue.all_paused
        self.pause_button.setText("Resume all" if paused else "Pause all")
        icons.bind(self.pause_button, "play" if paused else "pause", "text_muted", 16)
        tasks = self._model.tasks
        self.retry_button.setEnabled(
            any(t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED) for t in tasks)
        )
        self.clear_button.setEnabled(any(not self._queue.in_flight(t.task_id) for t in tasks))

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------
    @Slot()
    def fetch_info(self) -> None:
        links = self._validated_links()
        if not links:
            return
        url = links[0]
        if classify_url(url) == "playlist" and len(links) == 1:
            self.playlist_requested.emit(url)
            self.url_edit.clear()
            return
        self.fetch_button.setEnabled(False)
        self.fetch_button.setText("Fetching…")
        self.status_message.emit("Fetching video information…")

        worker = VideoInfoWorker(url)
        worker.signals.ready.connect(lambda info, url=url: self._on_info_ready(url, info))
        worker.signals.failed.connect(self._on_info_failed)
        worker.signals.message.connect(self.log_message)
        self._info_worker = worker
        self._meta_pool.start(worker)

    def _fetch_done(self) -> None:
        self.fetch_button.setText("Fetch")
        self.fetch_button.setEnabled(True)

    def _on_info_ready(self, url: str, info: dict) -> None:
        self._fetch_done()
        self._info = info
        self._info_url = url
        self.quality_combo.set_video_info(info)
        self.video_title.setText(elide(info.get("title", "Untitled"), 120))
        pieces = [
            info.get("uploader") or info.get("channel") or "",
            format_duration(info.get("duration") or 0),
        ]
        views = info.get("view_count")
        if views:
            pieces.append(f"{views:,} views")
        self.video_meta.setText("  ·  ".join(p for p in pieces if p and p != "—"))
        first_show = not self.preview_card.isVisible()
        self.preview_card.setVisible(True)
        if first_show:
            fade_in(self.preview_card, 260)
        self.status_message.emit("Video information loaded.")
        self.log_message.emit(f"Resolved: {info.get('title', '')}")

        self.thumbnail.clear()
        thumbnail = info.get("thumbnail")
        if thumbnail:
            self._load_thumbnail(thumbnail)

    @Slot(str)
    def _on_info_failed(self, error: str) -> None:
        self._fetch_done()
        self.quality_combo.set_video_info(None)
        self.status_message.emit("Could not read that link.")
        self.log_message.emit(f"Metadata error: {error}")
        self.toast.emit(ToastSpec("error", "Could not read that link", elide(error, 220)))

    def _load_thumbnail(self, url: str) -> None:
        reply = self._network.get(QNetworkRequest(QUrl(url)))

        def done() -> None:
            data = reply.readAll()
            reply.deleteLater()
            pixmap = QPixmap()
            if pixmap.loadFromData(data):
                self.thumbnail.set_pixmap(pixmap)

        reply.finished.connect(done)

    # ------------------------------------------------------------------
    # downloading
    # ------------------------------------------------------------------
    @Slot()
    def start_download(self) -> None:
        links = self._validated_links()
        if not links:
            return
        if not self.path_edit.text():
            self._warn("No folder", "Choose where to save the download.")
            return

        videos = [u for u in links if classify_url(u) != "playlist"]
        for url in links:
            if classify_url(url) == "playlist":
                self.playlist_requested.emit(url)

        running = {t.url for t in self._model.tasks if self._queue.in_flight(t.task_id)}
        skipped = [u for u in videos if u in running]
        videos = [u for u in videos if u not in running]
        if skipped:
            self._warn("Already downloading",
                       f"{len(skipped)} link{'s are' if len(skipped) > 1 else ' is'} "
                       "already in the queue.")
        if not videos:
            self.url_edit.clear()
            return

        destination = Path(self.path_edit.text())
        preset = preset_by_label(self.quality_combo.currentText())
        tasks = []
        for url in videos:
            task = DownloadTask(url=url)
            if self._info and url == self._info_url:
                task.title = self._info.get("title", "")
                task.duration = int(self._info.get("duration") or 0)
                task.uploader = self._info.get("uploader") or ""
            tasks.append(task)
        self._model.append_tasks(tasks)
        self._set_queue_visible(True)

        slots = self._pool.max_parallel
        queued = self._queue.enqueue(
            [QueueItem(t, destination, preset) for t in tasks],
            extras=self._settings.download_extras(),
        )
        self.url_edit.clear()
        self.log_message.emit(
            f"Queued {queued} video{'s' if queued != 1 else ''} [{preset.label}, "
            f"up to {slots} at once]"
        )
        what = "1 video" if queued == 1 else f"{queued} videos"
        self.status_message.emit(f"Added {what} to the queue at {preset.label}.")
        self._refresh_controls()
        self._update_summary()

    @Slot()
    def toggle_pause(self) -> None:
        """Pause every video download, or resume them if they are all paused."""
        if not self._queue.busy:
            return
        paused = self._queue.toggle_pause()
        self.status_message.emit("Downloads paused." if paused else "Resuming downloads…")
        self.log_message.emit("Paused video downloads." if paused
                              else "Resumed video downloads.")
        self._refresh_controls()

    @Slot()
    def cancel_download(self) -> None:
        if self._queue.busy:
            self._queue.cancel_all()
            self.status_message.emit("Cancelling…")
            self.log_message.emit("Cancel requested for all video downloads.")

    @Slot()
    def retry_failed(self) -> None:
        retry = [t for t in self._model.tasks
                 if t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED)]
        for task in retry:
            self._retry(task)

    def _retry(self, task: DownloadTask) -> None:
        if self._queue.in_flight(task.task_id):
            return
        destination = Path(self.path_edit.text())
        preset = preset_by_label(task.quality or self.quality_combo.currentText())
        self._queue.enqueue([QueueItem(task, destination, preset)],
                            extras=self._settings.download_extras())
        self._refresh_controls()

    def _remove(self, task: DownloadTask) -> None:
        self._model.remove_ids({task.task_id})
        self._after_removal()

    @Slot()
    def clear_finished(self) -> None:
        done = {t.task_id for t in self._model.tasks if not self._queue.in_flight(t.task_id)}
        self._model.remove_ids(done)
        self._after_removal()

    def _after_removal(self) -> None:
        if not self._model.tasks:
            self._set_queue_visible(False)
        self._refresh_controls()
        self._update_summary()

    def _show_context_menu(self, position) -> None:
        index = self.table.indexAt(position)
        task = self._model.task_at(index.row()) if index.isValid() else None
        if task is None:
            return
        menu = queue_menu(self, self._queue, task, retry=self._retry, remove=self._remove)
        menu.exec(self.table.viewport().mapToGlobal(position))

    # ------------------------------------------------------------------
    # queue feedback
    # ------------------------------------------------------------------
    def _schedule_summary(self) -> None:
        if not self._summary_timer.isActive():
            self._summary_timer.start()

    def _update_summary(self) -> None:
        tasks = self._model.tasks
        if not tasks:
            self.summary_label.setText("")
            self.stats.reset()
            self.progress_bar.set_busy(False)
            self.progress_bar.set_percent(0, animate=False)
            self._refresh_controls()
            return
        self.queue_title.setText(f"Queue  ·  {len(tasks)} video{'s' if len(tasks) != 1 else ''}")
        run = self._queue.run_tasks or tasks
        s = QueueController.stats(run)
        self.summary_label.setText(QueueController.stats(tasks).describe())

        only = run[0] if len(run) == 1 else None
        if only is not None and only.status.is_active:
            if only.status is TaskStatus.MERGING:
                status = "Finishing up"
            elif only.status is TaskStatus.FETCHING:
                status = "Preparing"
            else:
                status = f"{only.progress.percent:.0f}%"
                if only.progress.format_note:
                    status += f" · {only.progress.format_note}"
        elif s.active:
            status = f"{s.active} downloading"
            if s.queued:
                status += f" · {s.queued} queued"
        elif s.paused:
            status = f"Paused · {s.percent:.0f}%"
        elif s.queued:
            status = "Waiting for a slot"
        elif self._queue.busy:
            status = "Finishing up"
        elif s.total == 1:
            status = run[0].status.value
        else:
            status = f"{s.done} of {s.total} done"
        self.stats.set("status", status)
        for key, value in stat_values(s).items():
            self.stats.set(key, value)

        tone = "accent"
        if not self._queue.busy:
            tone = "success" if not (s.failed or s.cancelled) else (
                "danger" if s.failed and not s.done else "warning")
        elif s.paused and not s.active:
            tone = "warning"
        self.progress_bar.set_tone(tone)
        any_sized = any(t.progress.total_bytes for t in run if t.status.is_active)
        self.progress_bar.set_busy(bool(s.active) and not any_sized and s.percent == 0)
        self.progress_bar.set_percent(s.percent)
        self._refresh_controls()

    def _on_busy_changed(self, busy: bool) -> None:
        self.busy_changed.emit(busy)
        self._refresh_controls()

    def _on_completed(self, task: DownloadTask, path: str) -> None:
        size = task.progress.total_bytes
        if path and Path(path).is_file():
            size = Path(path).stat().st_size
        self.download_completed.emit(
            HistoryEntry(
                title=task.title or (Path(path).stem if path else ""),
                url=task.url,
                path=path,
                quality=task.quality,
                size_bytes=size,
            )
        )
        name = Path(path).name if path else "the video"
        self.status_message.emit(f"Saved {name}")
        if len(self._queue.run_tasks) == 1:
            folder = str(Path(path).parent) if path else self.path_edit.text()
            self.toast.emit(
                ToastSpec(
                    "success",
                    "Download complete",
                    elide(name, 90),
                    action_text="Show in folder",
                    action=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
                )
            )

    def _on_failed(self, task: DownloadTask, error: str) -> None:
        if len(self._queue.run_tasks) == 1:
            self.status_message.emit("Download failed.")
            self.toast.emit(ToastSpec("error", "Download failed", elide(error, 220)))

    def _on_run_finished(self, run: list[DownloadTask]) -> None:
        self._update_summary()
        if len(run) <= 1:
            if run and run[0].status is TaskStatus.CANCELLED:
                self.status_message.emit("Download cancelled.")
            return
        done = sum(1 for t in run if t.status is TaskStatus.COMPLETED)
        failed = sum(1 for t in run if t.status is TaskStatus.FAILED)
        cancelled = sum(1 for t in run if t.status is TaskStatus.CANCELLED)
        summary = f"{done} downloaded"
        if failed:
            summary += f", {failed} failed"
        if cancelled:
            summary += f", {cancelled} cancelled"
        self.status_message.emit(summary)
        self.log_message.emit(f"Video queue finished — {summary}.")
        folder = self.path_edit.text()
        self.toast.emit(
            ToastSpec(
                "success" if not failed and not cancelled else "warning",
                "Downloads finished",
                summary + ".",
                action_text="Retry failed" if failed else "Open folder",
                action=self.retry_failed if failed
                else lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
            )
        )

    def shutdown(self) -> None:
        self._queue.cancel_all()
