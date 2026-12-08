"""The Video page: fetch metadata, pick a quality, download one video."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThreadPool, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.formats import preset_by_label
from ..core.history import HistoryEntry
from ..core.tasks import (
    DownloadTask,
    Progress,
    TaskStatus,
    format_bytes,
    format_duration,
    format_speed,
)
from ..core.workers import DownloadPool, DownloadWorker, VideoInfoWorker
from ..settings import Settings
from . import icons
from .common import Card, StatRow, button, elide, looks_like_url
from .effects import AnimatedProgressBar, ToastSpec, fade_in
from .quality import QualityCombo
from .widgets import ResponsiveRow, RoundedImage

THUMB_W, THUMB_H = 192, 108


class SingleVideoTab(QWidget):
    """One video at a time — the pool here is deliberately one thread wide."""

    log_message = Signal(str)
    busy_changed = Signal(bool)
    status_message = Signal(str)
    toast = Signal(object)  # ToastSpec
    download_completed = Signal(object)  # HistoryEntry

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._pool = DownloadPool(max_parallel=1)
        self._meta_pool = QThreadPool()
        self._network = QNetworkAccessManager(self)
        self._task: DownloadTask | None = None
        self._worker: DownloadWorker | None = None
        self._info_worker: VideoInfoWorker | None = None
        self._info: dict = {}
        self._running = False

        self._build_ui()
        self._set_running(False)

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
        outer.addStretch(1)

    def _build_url_card(self) -> Card:
        card = Card("Video link", subtitle="Paste a link, or drop one anywhere on the window.")
        row = QHBoxLayout()
        row.setSpacing(8)

        self.url_edit = QLineEdit()
        self.url_edit.setObjectName("UrlField")
        self.url_edit.setPlaceholderText("https://www.youtube.com/watch?v=…")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setMinimumWidth(60)
        self.url_edit.returnPressed.connect(self.fetch_info)

        self.paste_button = button(icon="paste", kind="IconButton",
                                   tooltip="Paste a link from the clipboard")
        self.paste_button.clicked.connect(self._paste)

        self.fetch_button = button("Fetch", icon="search")
        self.fetch_button.clicked.connect(self.fetch_info)

        row.addWidget(self.url_edit, 1)
        row.addWidget(self.paste_button)
        row.addWidget(self.fetch_button)
        card.add_layout(row)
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
        options.add_field("Save to", folder, 1)
        card.add(options)

        actions = ResponsiveRow(spacing=8, min_breakpoint=360)
        self.download_button = button("Download", icon="download", kind="Primary")
        self.download_button.setMinimumWidth(150)
        self.download_button.clicked.connect(self.start_download)

        self.pause_button = button("Pause", icon="pause",
                                   tooltip="Pause the download and pick it up later (Ctrl+Shift+P)")
        self.pause_button.setMinimumWidth(104)
        self.pause_button.clicked.connect(self.toggle_pause)

        self.cancel_button = button("Cancel", icon="stop")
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

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _paste(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_edit.setText(text)

    def _on_quality_changed(self, label: str) -> None:
        self._settings.quality = label

    def set_quality(self, label: str) -> None:
        if not self._running:
            self.quality_combo.setCurrentText(label)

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
        return self._running

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.download_button.setEnabled(not running)
        self.cancel_button.setEnabled(running)
        self.pause_button.setEnabled(running)
        if not running:
            self._show_paused(False)
        self.fetch_button.setEnabled(not running)
        self.url_edit.setReadOnly(running)
        self.quality_combo.setEnabled(not running)
        self.browse_button.setEnabled(not running)
        self.busy_changed.emit(running)

    def _warn(self, title: str, message: str) -> None:
        self.toast.emit(ToastSpec("warning", title, message))

    def _validated_url(self) -> str | None:
        url = self.url_edit.text().strip()
        if not url:
            self._warn("No link yet", "Paste a YouTube video link first.")
            self.url_edit.setFocus()
            return None
        if not looks_like_url(url):
            self._warn("That isn't a link", "It should start with http:// or https://.")
            self.url_edit.setFocus()
            return None
        return url

    def open_url(self, url: str, fetch: bool = True) -> None:
        """Load a link from elsewhere (drag-and-drop, clipboard) and fetch it."""
        if self._running:
            self._warn("A download is running", "Finish or cancel it before loading a new link.")
            return
        self.url_edit.setText(url)
        if fetch:
            self.fetch_info()

    # ------------------------------------------------------------------
    # metadata
    # ------------------------------------------------------------------
    @Slot()
    def fetch_info(self) -> None:
        url = self._validated_url()
        if not url:
            return
        self.fetch_button.setEnabled(False)
        self.fetch_button.setText("Fetching…")
        self.status_message.emit("Fetching video information…")
        self.stats.set("status", "Fetching")
        self.progress_bar.set_tone("accent")
        self.progress_bar.set_busy(True)

        worker = VideoInfoWorker(url)
        worker.signals.ready.connect(self._on_info_ready)
        worker.signals.failed.connect(self._on_info_failed)
        worker.signals.message.connect(self.log_message)
        self._info_worker = worker
        self._meta_pool.start(worker)

    def _fetch_done(self) -> None:
        self.fetch_button.setText("Fetch")
        self.fetch_button.setEnabled(not self._running)
        if not self._running:
            self.progress_bar.set_busy(False)

    @Slot(object)
    def _on_info_ready(self, info: dict) -> None:
        self._fetch_done()
        self._info = info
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
        self.stats.set("status", "Ready")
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
        self.stats.set("status", "—")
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
        url = self._validated_url()
        if not url:
            return
        if not self.path_edit.text():
            self._warn("No folder", "Choose where to save the download.")
            return
        destination = Path(self.path_edit.text())

        preset = preset_by_label(self.quality_combo.currentText())
        title = self._info.get("title", "") if self._info else ""
        self._task = DownloadTask(url=url, title=title)
        worker = DownloadWorker(
            self._task, destination, preset, extras=self._settings.download_extras()
        )
        worker.signals.started.connect(lambda _: self.stats.set("status", "Starting"))
        worker.signals.progress.connect(self._on_progress)
        worker.signals.finished.connect(self._on_finished)
        worker.signals.failed.connect(self._on_failed)
        worker.signals.cancelled.connect(self._on_cancelled)
        worker.signals.message.connect(lambda _tid, line: self.log_message.emit(line))
        self._worker = worker

        self.progress_bar.set_tone("accent")
        self.progress_bar.set_percent(0, animate=False)
        self.progress_bar.set_busy(True)
        self.stats.reset()
        self._set_running(True)
        self.status_message.emit(f"Downloading at {preset.label}…")
        self.log_message.emit(f"Starting download: {url} [{preset.label}]")
        self._pool.submit(worker)

    @property
    def is_paused(self) -> bool:
        return self._running and self._worker is not None and self._worker.is_paused

    def _show_paused(self, paused: bool) -> None:
        self.pause_button.setText("Resume" if paused else "Pause")
        icons.bind(self.pause_button, "play" if paused else "pause", "text_muted", 16)

    @Slot()
    def toggle_pause(self) -> None:
        """Pause a running download, or resume a paused one."""
        if not self._running or self._worker is None:
            return
        if self._worker.is_paused:
            self._worker.resume()
            self._show_paused(False)
            self.progress_bar.set_tone("accent")
            self.stats.set("status", "Resuming")
            self.status_message.emit("Resuming download…")
            self.log_message.emit("Download resumed.")
        else:
            self._worker.pause()
            self._show_paused(True)
            self.status_message.emit("Pausing…")
            self.log_message.emit("Download paused.")

    @Slot()
    def cancel_download(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self.stats.set("status", "Cancelling")
            self.status_message.emit("Cancelling…")

    @Slot(int, object)
    def _on_progress(self, _task_id: int, progress: Progress) -> None:
        if progress.status is TaskStatus.MERGING:
            self.progress_bar.set_percent(100)
            self.progress_bar.set_tone("warning")
            self.progress_bar.set_busy(True)
            self.stats.set("status", "Finishing up")
            self.stats.set("speed", "—")
            self.stats.set("eta", "—")
            return
        if progress.status is TaskStatus.FETCHING:
            self.stats.set("status", "Preparing")
            return
        if progress.status is TaskStatus.PAUSED:
            self.progress_bar.set_busy(False)
            self.progress_bar.set_tone("warning")
            if progress.percent:
                self.progress_bar.set_percent(progress.percent)
            self.stats.set("status", f"Paused · {progress.percent:.0f}%")
            self.stats.set("speed", "—")
            self.stats.set("eta", "—")
            self.status_message.emit("Download paused.")
            return
        if self.is_paused:
            return  # a last update raced the pause; keep showing "Paused"
        # Live streams and some formats report no total: sweep instead of sitting at 0%.
        self.progress_bar.set_busy(not progress.total_bytes)
        self.progress_bar.set_tone("accent")
        self.progress_bar.set_percent(progress.percent)
        label = f"{progress.percent:.0f}%"
        if progress.format_note:
            label = f"{label} · {progress.format_note}"
        self.stats.set("status", label)
        self.stats.set("size", format_bytes(progress.total_bytes))
        self.stats.set("speed", format_speed(progress.speed))
        self.stats.set("eta", format_duration(progress.eta))
        if self._task is not None:
            self._task.progress = progress

    def _finish_bar(self, tone: str, percent: float | None = None) -> None:
        self.progress_bar.set_busy(False)
        self.progress_bar.set_tone(tone)
        if percent is not None:
            self.progress_bar.set_percent(percent)

    @Slot(int, str)
    def _on_finished(self, task_id: int, path: str) -> None:
        self._pool.release(task_id)
        self._finish_bar("success", 100)
        self.stats.set("status", "Completed")
        self.stats.set("speed", "—")
        self.stats.set("eta", "—")
        self._set_running(False)
        target = path or self.path_edit.text()
        name = Path(path).name if path else "the video"
        self.status_message.emit(f"Saved {name}")
        self.log_message.emit(f"Completed: {path}")

        task = self._task
        size = task.progress.total_bytes if task else 0
        if path and Path(path).is_file():
            size = Path(path).stat().st_size
        self.download_completed.emit(
            HistoryEntry(
                title=(task.title if task and task.title else Path(path).stem if path else ""),
                url=task.url if task else self.url_edit.text().strip(),
                path=path,
                quality=self.quality_combo.currentText(),
                size_bytes=size,
            )
        )
        folder = str(Path(target).parent) if path else target
        self.toast.emit(
            ToastSpec(
                "success",
                "Download complete",
                elide(name, 90),
                action_text="Show in folder",
                action=lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
            )
        )

    @Slot(int, str)
    def _on_failed(self, task_id: int, error: str) -> None:
        self._pool.release(task_id)
        self._finish_bar("danger")
        self.stats.set("status", "Failed")
        self._set_running(False)
        self.status_message.emit("Download failed.")
        self.log_message.emit(f"Failed: {error}")
        self.toast.emit(ToastSpec("error", "Download failed", elide(error, 220)))

    @Slot(int)
    def _on_cancelled(self, task_id: int) -> None:
        self._pool.release(task_id)
        self._finish_bar("accent", 0)
        self.stats.set("status", "Cancelled")
        self._set_running(False)
        self.status_message.emit("Download cancelled.")
        self.log_message.emit("Download cancelled by user.")

    def shutdown(self) -> None:
        self._pool.cancel_all()
        self._pool.wait_for_done(3000)
