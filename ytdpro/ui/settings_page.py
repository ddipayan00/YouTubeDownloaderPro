"""The Settings page: appearance, download defaults and behaviour."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.bandwidth import GOVERNOR
from ..core.engine import COOKIE_BROWSERS, find_ffmpeg, set_cookie_source
from ..settings import MAX_PARALLEL, MIN_PARALLEL, THEME_MODES, Settings
from . import theme
from .common import Card, button
from .quality import QualityCombo
from .widgets import ColorSwatch, ResponsiveRow, SegmentedControl, ToggleSwitch

THEME_LABELS = ("System", "Light", "Dark")


def setting_row(title: str, description: str, control: QWidget) -> QWidget:
    """Title + description on the left, the control on the right (stacks when narrow)."""
    row = ResponsiveRow(spacing=16, min_breakpoint=440, measure="min")
    texts = QWidget()
    col = QVBoxLayout(texts)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(2)
    t = QLabel(title)
    t.setStyleSheet("font-weight: 600;")
    col.addWidget(t)
    if description:
        d = QLabel(description)
        d.setObjectName("Faint")
        d.setWordWrap(True)
        d.setMinimumWidth(10)
        col.addWidget(d)
    texts.setMinimumWidth(10)
    row.add(texts, 1)
    row.add(control)
    return row


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("Separator")
    return line


class SettingsPage(QWidget):
    COOKIE_FILE = "__file__"

    theme_mode_changed = Signal(str)
    accent_changed = Signal(str)
    download_dir_changed = Signal(str)
    quality_changed = Signal(str)
    parallel_changed = Signal(int)
    cookies_changed = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)
        outer.addWidget(self._appearance_card())
        outer.addWidget(self._downloads_card())
        outer.addWidget(self._processing_card())
        outer.addWidget(self._behaviour_card())
        outer.addWidget(self._about_card())
        outer.addStretch(1)
        self.load()

    # ------------------------------------------------------------------
    def _appearance_card(self) -> Card:
        card = Card("Appearance")
        self.theme_control = SegmentedControl(list(THEME_LABELS))
        self.theme_control.currentChanged.connect(self._on_theme_mode)
        card.add(setting_row("Theme", "System follows your computer's light or dark setting.",
                             self.theme_control))
        card.add(separator())

        swatches = QWidget()
        row = QHBoxLayout(swatches)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self._swatch_group = QButtonGroup(self)
        self._swatch_group.setExclusive(True)
        self._swatches: dict[str, ColorSwatch] = {}
        for name, (light, dark) in theme.ACCENTS.items():
            sw = ColorSwatch(name, dark if theme.current().is_dark else light)
            self._swatch_group.addButton(sw)
            self._swatches[name] = sw
            row.addWidget(sw)
            sw.clicked.connect(lambda _=False, n=name: self._on_accent(n))
        card.add(setting_row("Accent colour", "Used for buttons, progress and highlights.",
                             swatches))
        theme.bus().changed.connect(self._retint_swatches)
        return card

    def _downloads_card(self) -> Card:
        card = Card("Downloads")

        folder = QWidget()
        folder_row = QHBoxLayout(folder)
        folder_row.setContentsMargins(0, 0, 0, 0)
        folder_row.setSpacing(8)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("PathField")
        self.path_edit.setReadOnly(True)
        self.path_edit.setMinimumWidth(240)
        browse = button("Change…", icon="folder")
        browse.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.path_edit, 1)
        folder_row.addWidget(browse)
        card.add(setting_row("Download folder", "", folder))
        card.add(separator())

        self.quality_combo = QualityCombo()
        self.quality_combo.setMinimumWidth(220)
        self.quality_combo.currentTextChanged.connect(self._on_quality)
        card.add(setting_row("Default quality", "Pre-selected on the Video and Playlist pages.",
                             self.quality_combo))
        card.add(separator())

        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(MIN_PARALLEL, MAX_PARALLEL)
        self.parallel_spin.setMinimumWidth(90)
        self.parallel_spin.valueChanged.connect(self._on_parallel)
        card.add(setting_row("Simultaneous downloads",
                             "How many videos download at once, across the Video and Playlist "
                             "pages. The rest wait in the queue.",
                             self.parallel_spin))
        card.add(separator())

        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 1_000_000)
        self.speed_spin.setSingleStep(256)
        self.speed_spin.setSuffix(" KB/s")
        self.speed_spin.setSpecialValueText("Unlimited")
        self.speed_spin.setMinimumWidth(140)
        self.speed_spin.valueChanged.connect(self._on_speed)
        card.add(setting_row("Total speed limit",
                             "For all downloads together, shared equally between the ones "
                             "running. Applies straight away, also to running downloads. "
                             "Unlimited still shares your connection fairly.",
                             self.speed_spin))
        card.add(separator())

        self.cookies_combo = QComboBox()
        self.cookies_combo.addItem("Off", "")
        for key, name in COOKIE_BROWSERS:
            self.cookies_combo.addItem(f"From {name}", key)
        self.cookies_combo.addItem("From a cookies.txt file…", self.COOKIE_FILE)
        self.cookies_combo.setMinimumWidth(220)
        self.cookies_combo.activated.connect(self._on_cookies)
        self.cookies_row = setting_row(
            "Sign-in cookies",
            "Fixes YouTube's \"confirm you're not a bot\" check by sending your YouTube "
            "sign-in from a browser where you are logged in. The cookies are read locally and "
            "only sent to YouTube.",
            self.cookies_combo,
        )
        card.add(self.cookies_row)
        return card

    def _processing_card(self) -> Card:
        card = Card("After downloading", subtitle="These steps use ffmpeg; they are skipped "
                    "when it is not available.")
        self.metadata_switch = ToggleSwitch()
        self.metadata_switch.toggled.connect(self._on_metadata)
        card.add(setting_row("Embed title, channel and chapters",
                             "Players and media libraries show proper details.",
                             self.metadata_switch))
        card.add(separator())
        self.subs_switch = ToggleSwitch()
        self.subs_switch.toggled.connect(self._on_subs)
        card.add(setting_row("Embed English subtitles",
                             "When a video has them. Toggle them on in your player.",
                             self.subs_switch))
        return card

    def _behaviour_card(self) -> Card:
        card = Card("Behaviour")
        self.notify_switch = ToggleSwitch()
        self.notify_switch.toggled.connect(self._on_notify)
        card.add(setting_row("Desktop notifications",
                             "Announce finished downloads while the window is in the background.",
                             self.notify_switch))
        card.add(separator())
        self.clipboard_switch = ToggleSwitch()
        self.clipboard_switch.toggled.connect(self._on_clipboard)
        card.add(setting_row("Offer copied links",
                             "When you come back to the app with a YouTube link copied, offer to "
                             "open it.", self.clipboard_switch))
        return card

    def _about_card(self) -> Card:
        card = Card("About")
        self.about_label = QLabel()
        self.about_label.setObjectName("Muted")
        self.about_label.setWordWrap(True)
        card.add(self.about_label)
        return card

    # ------------------------------------------------------------------
    def load(self) -> None:
        """Pull every value from Settings (called when the page is shown)."""
        s = self._settings
        self._loading = True
        try:
            self.theme_control.setCurrentIndex(THEME_MODES.index(s.theme_mode), animate=False)
            accent = s.accent if s.accent in self._swatches else theme.DEFAULT_ACCENT
            self._swatches[accent].setChecked(True)
            self.path_edit.setText(s.download_dir)
            self.path_edit.setCursorPosition(0)
            self.quality_combo.setCurrentText(s.quality)
            self.parallel_spin.setValue(s.max_parallel)
            self.speed_spin.setValue(s.speed_limit_kib)
            self.metadata_switch.setChecked(s.embed_metadata)
            self.subs_switch.setChecked(s.embed_subtitles)
            self.notify_switch.setChecked(s.notify)
            self.clipboard_switch.setChecked(s.watch_clipboard)
            self._show_cookie_choice()
        finally:
            self._loading = False
        self._update_about()

    def _update_about(self) -> None:
        try:
            import yt_dlp.version

            ytdlp = yt_dlp.version.__version__
        except Exception:
            ytdlp = "unknown"
        ffmpeg = find_ffmpeg()
        self.about_label.setText(
            f"Version {__version__}  ·  yt-dlp {ytdlp}  ·  "
            + (f"ffmpeg found in {ffmpeg}" if ffmpeg else "ffmpeg not found — high qualities "
               "and audio conversion are limited")
        )

    def showEvent(self, event) -> None:  # noqa: N802
        self.load()
        super().showEvent(event)

    def _retint_swatches(self, palette) -> None:
        for name, sw in self._swatches.items():
            light, dark = theme.ACCENTS[name]
            sw.set_colour(dark if palette.is_dark else light)

    # ------------------------------------------------------------------
    def _on_theme_mode(self, index: int) -> None:
        if self._loading:
            return
        mode = THEME_MODES[index]
        self._settings.theme_mode = mode
        self.theme_mode_changed.emit(mode)

    def _on_accent(self, name: str) -> None:
        if self._loading:
            return
        self._settings.accent = name
        self.accent_changed.emit(name)

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose download folder",
                                                  self.path_edit.text())
        if folder:
            self.path_edit.setText(folder)
            self._settings.download_dir = folder
            self.download_dir_changed.emit(folder)

    def _on_quality(self, label: str) -> None:
        if self._loading:
            return
        self._settings.quality = label
        self.quality_changed.emit(label)

    def _on_parallel(self, value: int) -> None:
        if self._loading:
            return
        self._settings.max_parallel = value
        self.parallel_changed.emit(value)

    def _show_cookie_choice(self) -> None:
        s = self._settings
        if s.cookies_browser:
            index = self.cookies_combo.findData(s.cookies_browser)
        elif s.cookies_file:
            index = self.cookies_combo.findData(self.COOKIE_FILE)
            self.cookies_combo.setItemText(
                index, f"From {s.cookies_file.replace(chr(92), '/').rsplit('/', 1)[-1]}"
            )
        else:
            index = 0
        self.cookies_combo.setCurrentIndex(max(0, index))
        self.cookies_combo.setToolTip(s.cookies_file if s.cookies_file and not
                                      s.cookies_browser else "")

    def _on_cookies(self, index: int) -> None:
        key = self.cookies_combo.itemData(index)
        if key == self.COOKIE_FILE:
            path, _ = QFileDialog.getOpenFileName(
                self, "Choose a cookies.txt file", self._settings.cookies_file,
                "Cookies (*.txt);;All files (*)",
            )
            if not path:
                self._show_cookie_choice()  # cancelled: keep the previous choice
                return
            self._settings.cookies_browser = ""
            self._settings.cookies_file = path
        else:
            self._settings.cookies_browser = key
        set_cookie_source(self._settings.cookie_source())
        self._show_cookie_choice()
        self.cookies_changed.emit()

    def focus_cookies(self) -> None:
        """Scroll the cookie setting into view and open its list."""
        self.cookies_combo.setFocus()
        self.cookies_combo.showPopup()

    def _on_speed(self, value: int) -> None:
        if not self._loading:
            self._settings.speed_limit_kib = value
            GOVERNOR.set_total_limit(value * 1024)

    def _on_metadata(self, on: bool) -> None:
        if not self._loading:
            self._settings.embed_metadata = on

    def _on_subs(self, on: bool) -> None:
        if not self._loading:
            self._settings.embed_subtitles = on

    def _on_notify(self, on: bool) -> None:
        if not self._loading:
            self._settings.notify = on

    def _on_clipboard(self, on: bool) -> None:
        if not self._loading:
            self._settings.watch_clipboard = on
