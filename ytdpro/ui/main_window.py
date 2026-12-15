"""Application shell: backdrop, sidebar, animated pages, activity drawer, toasts."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QEasingCurve, QEvent, QSize, QTimer, QVariantAnimation, Slot
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..core.bandwidth import GOVERNOR
from ..core.engine import (
    JS_RUNTIME_HINT,
    cookie_source,
    describe_js_runtime,
    find_ffmpeg,
    set_cookie_source,
)
from ..core.history import HistoryEntry, HistoryStore
from ..core.workers import DownloadPool
from ..settings import Settings, app_data_dir
from . import icons, theme
from .common import ScrollPage, classify_url, elide, is_youtube_url
from .effects import FadeStack, GlassBackdrop, ToastHost, ToastSpec
from .history_page import HistoryPage
from .playlist_tab import PlaylistTab
from .settings_page import SettingsPage
from .sidebar import Sidebar
from .single_tab import SingleVideoTab

LOG_LIMIT = 2000
LOG_HEIGHT = 170
COMPACT_BELOW = 860
APP_NAME = "YouTube Downloader Pro"

PAGES = (
    ("Video", "video", "Download one video or many at once; extras wait in the queue."),
    ("Playlist", "playlist", "Queue whole playlists and download several videos at once."),
    ("History", "history", "Everything you have downloaded, in one place."),
    ("Settings", "settings", "Appearance, download defaults and behaviour."),
)
PAGE_VIDEO, PAGE_PLAYLIST, PAGE_HISTORY, PAGE_SETTINGS = range(4)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, history: HistoryStore | None = None) -> None:
        super().__init__()
        self._settings = settings
        self._busy_tabs: set[str] = set()
        self._last_clipboard = ""
        self._has_ffmpeg = find_ffmpeg() is not None
        self._history = history or HistoryStore(app_data_dir() / "history.json")
        set_cookie_source(settings.cookie_source())
        GOVERNOR.set_total_limit(settings.speed_limit_kib * 1024)

        self._palette = theme.resolve(settings.theme_mode, settings.accent)
        app = QApplication.instance()
        if app is not None:
            theme.apply(app, self._palette)

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(QSize(560, 520))
        self.setAcceptDrops(True)

        # One pool for the whole app: the "at once" limit spans both pages, and
        # anything past it waits in a single queue.
        self.download_pool = DownloadPool(max_parallel=settings.max_parallel)
        self.single_tab = SingleVideoTab(settings, self._palette, self.download_pool, self)
        self.playlist_tab = PlaylistTab(settings, self._palette, self.download_pool, self)
        self.history_page = HistoryPage(self._history, self)
        self.settings_page = SettingsPage(settings, self)

        self._build_ui()
        self._build_tray()
        self._connect_pages()
        self._build_shortcuts()
        self._on_theme_applied()
        self._restore_geometry()
        self._report_ffmpeg()

        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda _s: self._follow_system())

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.backdrop = GlassBackdrop()
        root = QHBoxLayout(self.backdrop)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        self.sidebar = Sidebar(APP_NAME)
        for label, icon_name, _sub in PAGES:
            self.sidebar.add_item(label, icon_name)
        root.addWidget(self.sidebar)

        column = QWidget()
        column.setObjectName("Transparent")
        col = QVBoxLayout(column)
        col.setContentsMargins(4, 2, 0, 0)
        col.setSpacing(10)

        header = QWidget()
        header.setObjectName("Transparent")
        head = QVBoxLayout(header)
        head.setContentsMargins(4, 4, 4, 2)
        head.setSpacing(2)
        self.page_title = QLabel()
        self.page_title.setObjectName("PageTitle")
        self.page_subtitle = QLabel()
        self.page_subtitle.setObjectName("PageSubtitle")
        self.page_subtitle.setMinimumWidth(10)
        head.addWidget(self.page_title)
        head.addWidget(self.page_subtitle)
        col.addWidget(header)

        self.stack = FadeStack()
        for page in (self.single_tab, self.playlist_tab, self.history_page, self.settings_page):
            holder = QWidget()
            lay = QVBoxLayout(holder)
            lay.setContentsMargins(0, 0, 6, 4)  # keep cards clear of the scrollbar
            lay.addWidget(page)
            self.stack.addWidget(ScrollPage(holder))
        col.addWidget(self.stack, 1)

        col.addWidget(self._build_log_panel())
        col.addWidget(self._build_footer())
        root.addWidget(column, 1)

        self.setCentralWidget(self.backdrop)
        self.toasts = ToastHost(self.backdrop)
        self._show_page(PAGE_VIDEO, animate=False)

    def _build_log_panel(self) -> QPlainTextEdit:
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("Log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_LIMIT)
        self.log_view.setMaximumHeight(0)
        self.log_view.setVisible(False)
        self.log_view.setPlaceholderText("Download activity appears here.")
        self._log_anim = QVariantAnimation(self)
        self._log_anim.setDuration(240)
        self._log_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._log_anim.valueChanged.connect(lambda h: self.log_view.setMaximumHeight(int(h)))
        self._log_anim.finished.connect(self._log_anim_done)
        return self.log_view

    def _build_footer(self) -> QWidget:
        footer = QWidget()
        footer.setObjectName("Transparent")
        row = QHBoxLayout(footer)
        row.setContentsMargins(6, 0, 2, 0)
        row.setSpacing(8)
        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("Faint")
        self.status_label.setMinimumWidth(10)

        self.ffmpeg_chip = QFrame()
        self.ffmpeg_chip.setObjectName("Chip")
        chip = QHBoxLayout(self.ffmpeg_chip)
        chip.setContentsMargins(9, 3, 10, 3)
        chip.setSpacing(6)
        self.ffmpeg_dot = QLabel("●")
        self.ffmpeg_label = QLabel()
        self.ffmpeg_label.setObjectName("ChipText")
        chip.addWidget(self.ffmpeg_dot)
        chip.addWidget(self.ffmpeg_label)

        row.addWidget(self.status_label, 1)
        row.addWidget(self.ffmpeg_chip)
        return footer

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self)
            self.tray.setToolTip(APP_NAME)
            self.tray.activated.connect(lambda _reason: self._bring_to_front())

    def _build_shortcuts(self) -> None:
        bindings = [
            (QKeySequence("Ctrl+L"), lambda: self.sidebar.log_button.toggle()),
            (QKeySequence("Ctrl+T"), self.toggle_theme),
            (QKeySequence("Ctrl+Q"), self.close),
            (QKeySequence("Ctrl+,"), lambda: self.sidebar.set_current(PAGE_SETTINGS)),
            # Older muscle memory: Ctrl+D video, Ctrl+P playlist.
            (QKeySequence("Ctrl+D"), lambda: self.sidebar.set_current(PAGE_VIDEO)),
            (QKeySequence("Ctrl+P"), lambda: self.sidebar.set_current(PAGE_PLAYLIST)),
            (QKeySequence("Ctrl+Shift+P"), self.toggle_pause),
        ]
        for i in range(len(PAGES)):
            bindings.append(
                (QKeySequence(f"Ctrl+{i + 1}"), lambda i=i: self.sidebar.set_current(i))
            )
        for key, slot in bindings:
            action = QAction(self)
            action.setShortcut(key)
            action.triggered.connect(slot)
            self.addAction(action)

    def _connect_pages(self) -> None:
        self.sidebar.current_changed.connect(self._show_page)
        self.sidebar.log_toggled.connect(self._toggle_log)
        self.sidebar.theme_clicked.connect(self.toggle_theme)

        for name, index, tab in (("single", PAGE_VIDEO, self.single_tab),
                                 ("playlist", PAGE_PLAYLIST, self.playlist_tab)):
            tab.log_message.connect(self.append_log)
            tab.status_message.connect(self.set_status)
            tab.toast.connect(self.notify)
            tab.download_completed.connect(self._record_download)
            tab.busy_changed.connect(
                lambda busy, name=name, index=index: self._set_tab_busy(name, index, busy)
            )
        self.history_page.toast.connect(self.notify)

        # Keep the chosen folder consistent across pages.
        self.single_tab.path_edit.textChanged.connect(self.playlist_tab.set_download_dir)
        self.playlist_tab.path_edit.textChanged.connect(self.single_tab.set_download_dir)

        sp = self.settings_page
        sp.theme_mode_changed.connect(lambda _m: self._apply_theme())
        sp.accent_changed.connect(lambda _a: self._apply_theme())
        sp.download_dir_changed.connect(self.single_tab.set_download_dir)
        sp.download_dir_changed.connect(self.playlist_tab.set_download_dir)
        sp.quality_changed.connect(self.single_tab.set_quality)
        sp.quality_changed.connect(self.playlist_tab.set_quality)
        sp.parallel_changed.connect(self._set_parallel)
        self.single_tab.parallel_changed.connect(self._set_parallel)
        self.playlist_tab.parallel_changed.connect(self._set_parallel)
        # A playlist link pasted on the Video page is fetched and downloaded there.
        self.single_tab.playlist_requested.connect(
            lambda url: self.playlist_tab.open_url(url, download=True)
        )

    def _set_parallel(self, value: int) -> None:
        """Keep every "at once" control and the shared pool on the same number."""
        self.download_pool.set_max_parallel(value)
        self.single_tab.set_parallel(value)
        self.playlist_tab.set_parallel(value)
        if self.settings_page.parallel_spin.value() != value:
            self.settings_page.load()

    # ------------------------------------------------------------------
    # navigation
    # ------------------------------------------------------------------
    def section_names(self) -> list[str]:
        return self.sidebar.labels()

    @Slot(int)
    def _show_page(self, index: int, animate: bool = True) -> None:
        label, _icon, subtitle = PAGES[index]
        self.page_title.setText(label)
        self.page_subtitle.setText(subtitle)
        if animate:
            self.stack.set_current_animated(index)
        else:
            self.stack.setCurrentIndex(index)
        if self.sidebar.current_index() != index:
            self.sidebar.set_current(index)

    def toggle_pause(self) -> None:
        """Pause or resume downloads: the visible page's first, else whichever is busy."""
        pages = [self.single_tab, self.playlist_tab]
        if self.current_page() == PAGE_PLAYLIST:
            pages.reverse()
        for page in pages:
            if page.is_busy:
                page.toggle_pause()
                return

    def current_page(self) -> int:
        return self.stack.currentIndex()

    # ------------------------------------------------------------------
    # responsiveness
    # ------------------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802
        width = event.size().width()
        self.sidebar.set_compact(width < COMPACT_BELOW)
        self.page_subtitle.setVisible(width >= 700)
        super().resizeEvent(event)

    # ------------------------------------------------------------------
    # links: drag & drop and clipboard
    # ------------------------------------------------------------------
    @staticmethod
    def _url_from_mime(mime) -> str:
        if mime.hasUrls():
            for url in mime.urls():
                text = url.toString()
                if text.startswith("http"):
                    return text
        if mime.hasText():
            text = mime.text().strip().splitlines()[0] if mime.text().strip() else ""
            if text.startswith("http"):
                return text
        return ""

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._url_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        url = self._url_from_mime(event.mimeData())
        if url:
            event.acceptProposedAction()
            self.open_link(url)

    def open_link(self, url: str) -> None:
        """Send a link to the right page and start fetching it."""
        if classify_url(url) == "playlist":
            self.sidebar.set_current(PAGE_PLAYLIST)
            self.playlist_tab.open_url(url)
        else:
            self.sidebar.set_current(PAGE_VIDEO)
            self.single_tab.open_url(url)
        self._last_clipboard = url

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            # Give the clipboard a moment: some platforms update it after focus.
            QTimer.singleShot(150, self._check_clipboard)
        super().changeEvent(event)

    def _check_clipboard(self) -> None:
        if not self._settings.watch_clipboard:
            return
        text = QGuiApplication.clipboard().text().strip()
        if not text or text == self._last_clipboard or not is_youtube_url(text):
            return
        self._last_clipboard = text
        if text in (self.single_tab.url_edit.text().strip(),
                    self.playlist_tab.url_edit.text().strip()):
            return
        kind = classify_url(text)
        self.notify(ToastSpec(
            "info",
            "Playlist link copied" if kind == "playlist" else "Video link copied",
            elide(text, 70),
            action_text="Open it",
            action=lambda: self.open_link(text),
        ))

    # ------------------------------------------------------------------
    # notifications
    # ------------------------------------------------------------------
    @Slot(object)
    def notify(self, spec: ToastSpec) -> None:
        if (spec.kind == "error" and spec.action is None and "Sign-in cookies" in spec.message):
            # The bot check: offer the one setting that fixes it.
            spec.action_text = "Set up cookies"
            spec.action = self.show_cookie_settings
        self.toasts.show(spec)
        if (
            spec.kind in ("success", "error", "warning")
            and self.tray is not None
            and self._settings.notify
            and not self.isActiveWindow()
            and spec.title in ("Download complete", "Downloads finished", "Playlist finished",
                               "Download failed")
        ):
            icon = {
                "success": QSystemTrayIcon.MessageIcon.Information,
                "warning": QSystemTrayIcon.MessageIcon.Warning,
                "error": QSystemTrayIcon.MessageIcon.Critical,
            }[spec.kind]
            self.tray.show()
            self.tray.showMessage(spec.title, spec.message, icon, 6000)

    def show_cookie_settings(self) -> None:
        self.sidebar.set_current(PAGE_SETTINGS)
        page = self.stack.widget(PAGE_SETTINGS)
        QTimer.singleShot(250, lambda: (
            page.ensureWidgetVisible(self.settings_page.cookies_row),
            self.settings_page.focus_cookies(),
        ))

    def _bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    @Slot(object)
    def _record_download(self, entry: HistoryEntry) -> None:
        self.history_page.add(entry)

    # ------------------------------------------------------------------
    # busy state, log, status
    # ------------------------------------------------------------------
    def _set_tab_busy(self, name: str, index: int, busy: bool) -> None:
        """Track which pages have work in flight, so closing can warn about it."""
        if busy:
            self._busy_tabs.add(name)
        else:
            self._busy_tabs.discard(name)
        self.sidebar.set_busy(index, busy)

    @property
    def is_busy(self) -> bool:
        return bool(self._busy_tabs)

    @Slot(str)
    def append_log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"{timestamp}  {message}")

    @Slot(str)
    def set_status(self, message: str) -> None:
        self.status_label.setText(message)

    def _toggle_log(self, visible: bool) -> None:
        self._log_anim.stop()
        if visible:
            self.log_view.setVisible(True)
        self._log_anim.setStartValue(self.log_view.maximumHeight())
        self._log_anim.setEndValue(LOG_HEIGHT if visible else 0)
        self._log_anim.start()

    def _log_anim_done(self) -> None:
        if self.log_view.maximumHeight() == 0:
            self.log_view.setVisible(False)

    # ------------------------------------------------------------------
    # theme
    # ------------------------------------------------------------------
    @Slot()
    def toggle_theme(self) -> None:
        self._settings.theme_mode = "light" if self._palette.is_dark else "dark"
        self._apply_theme()
        self.settings_page.load()

    def _follow_system(self) -> None:
        if self._settings.theme_mode == "system":
            self._apply_theme()

    def _apply_theme(self) -> None:
        self._palette = theme.resolve(self._settings.theme_mode, self._settings.accent)
        app = QApplication.instance()
        if app is not None:
            theme.apply(app, self._palette)
        self._on_theme_applied()

    def _on_theme_applied(self) -> None:
        p = self._palette
        self.single_tab.apply_palette(p)
        self.playlist_tab.apply_palette(p)
        self.sidebar.set_theme_hint(p.is_dark)
        app_icon = icons.app_icon(p.accent, p.bloom_b)
        self.setWindowIcon(app_icon)
        if self.tray is not None:
            self.tray.setIcon(app_icon)
        self._style_ffmpeg_chip()

    def _report_ffmpeg(self) -> None:
        if self._has_ffmpeg:
            self.ffmpeg_label.setText("ffmpeg ready")
        else:
            self.ffmpeg_label.setText("ffmpeg missing")
            self.ffmpeg_chip.setToolTip(
                "Without ffmpeg, high-resolution video and audio streams cannot be merged.\n"
                "Install ffmpeg, or drop the binary in the app's bin/ folder."
            )
            self.append_log(
                "ffmpeg was not found — quality above 720p and audio extraction need it."
            )
        cookies = cookie_source()
        if cookies.enabled:
            self.append_log(f"Using YouTube sign-in cookies from {cookies.describe()}.")
        runtime = describe_js_runtime()
        if runtime:
            self.append_log(f"JavaScript runtime for YouTube: {runtime}")
            tip = self.ffmpeg_chip.toolTip()
            line = f"JavaScript runtime: {runtime}"
            self.ffmpeg_chip.setToolTip(f"{tip}\n\n{line}" if tip else line)
        else:
            self.append_log(JS_RUNTIME_HINT)
        self._style_ffmpeg_chip()

    def _style_ffmpeg_chip(self) -> None:
        colour = self._palette.success if self._has_ffmpeg else self._palette.warning
        self.ffmpeg_dot.setStyleSheet(f"color: {colour}; font-size: 10px;")

    # ------------------------------------------------------------------
    # window state
    # ------------------------------------------------------------------
    def _restore_geometry(self) -> None:
        saved = self._settings.geometry
        if saved:
            self.restoreGeometry(saved)
        else:
            self.resize(1120, 760)
        index = self._settings.nav_index
        if 0 <= index < len(PAGES) and index != PAGE_SETTINGS:
            self._show_page(index, animate=False)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.is_busy:
            answer = QMessageBox.question(
                self,
                "Downloads in progress",
                "Downloads are still running. Cancel them and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer is not QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._settings.geometry = self.saveGeometry().data()
        self._settings.nav_index = self.current_page()
        if self.tray is not None:
            self.tray.hide()
        self.single_tab.shutdown()
        self.playlist_tab.shutdown()
        self.download_pool.shutdown(3000)
        super().closeEvent(event)
