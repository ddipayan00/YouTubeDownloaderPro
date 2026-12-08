"""Small shared widgets and helpers used across pages."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import icons
from .effects import SmoothScroller

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_YT_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "music.youtube.com")


def looks_like_url(text: str) -> bool:
    return bool(_URL_RE.match(text.strip()))


def is_youtube_url(text: str) -> bool:
    text = text.strip()
    if not looks_like_url(text) or any(c.isspace() for c in text):
        return False
    host = (urlparse(text).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _YT_HOSTS)


def classify_url(text: str) -> str:
    """'playlist' for a playlist link, otherwise 'video'.

    A watch link that also carries ``list=`` is treated as the single video the
    user was looking at; only a bare playlist (``/playlist?list=`` or a list with
    no ``v=``) counts as a playlist.
    """
    parsed = urlparse(text.strip())
    query = parse_qs(parsed.query)
    if parsed.path.rstrip("/").endswith("/playlist") and "list" in query:
        return "playlist"
    if "list" in query and "v" not in query and "youtu.be" not in (parsed.hostname or ""):
        return "playlist"
    return "video"


def elide(text: str, limit: int = 70) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Card(QFrame):
    """A rounded glass panel with an optional title, the layout unit everywhere."""

    def __init__(self, title: str = "", parent: QWidget | None = None,
                 subtitle: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(20, 18, 20, 18)
        self._layout.setSpacing(14)
        if title:
            heading = QVBoxLayout()
            heading.setSpacing(2)
            label = QLabel(title)
            label.setObjectName("SectionTitle")
            heading.addWidget(label)
            if subtitle:
                sub = QLabel(subtitle)
                sub.setObjectName("Faint")
                sub.setWordWrap(True)
                heading.addWidget(sub)
            self._layout.addLayout(heading)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._layout.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout) -> None:
        self._layout.addLayout(layout)


class StatTile(QWidget):
    """A labelled read-only value, e.g. SPEED / 4.2 MB/s."""

    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)

        self._caption = QLabel(label.upper())
        self._caption.setObjectName("StatLabel")
        self._value = QLabel("—")
        self._value.setObjectName("StatValue")
        self._value.setMinimumWidth(10)

        layout.addWidget(self._caption)
        layout.addWidget(self._value)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, text: str) -> None:
        self._value.setText(text or "—")

    def value(self) -> str:
        return self._value.text()


class StatRow(QWidget):
    """Stat tiles in a grid that reflows from one row to two when narrow."""

    NARROW = 440

    def __init__(self, labels: tuple[str, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(20)
        self._grid.setVerticalSpacing(12)
        self._tiles: dict[str, StatTile] = {}
        self._order: list[StatTile] = []
        for label in labels:
            tile = StatTile(label)
            self._tiles[label.lower()] = tile
            self._order.append(tile)
        self._columns = 0
        self._place(len(self._order))
        self.setMinimumWidth(10)

    def _place(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        for tile in self._order:
            self._grid.removeWidget(tile)
        for i, tile in enumerate(self._order):
            self._grid.addWidget(tile, i // columns, i % columns)
        for c in range(len(self._order)):
            self._grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        wide = event.size().width() >= self.NARROW
        self._place(len(self._order) if wide else max(1, (len(self._order) + 1) // 2))
        super().resizeEvent(event)

    def set(self, key: str, value: str) -> None:
        tile = self._tiles.get(key.lower())
        if tile is not None:
            tile.set_value(value)

    def get(self, key: str) -> str:
        tile = self._tiles.get(key.lower())
        return tile.value() if tile else ""

    def reset(self) -> None:
        for tile in self._tiles.values():
            tile.set_value("—")


def field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("FieldLabel")
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return label


def button(text: str = "", icon: str = "", kind: str = "", role: str = "",
           tooltip: str = "") -> QPushButton:
    """A themed push button. ``kind`` is an objectName: Primary, Ghost, Link, IconButton."""
    btn = QPushButton(text)
    if kind:
        btn.setObjectName(kind)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    if icon:
        default_role = "accent_text" if kind == "Primary" else "text_muted"
        icons.bind(btn, icon, role or default_role, 16)
    return btn


def make_menu(parent: QWidget) -> QMenu:
    """A context menu with real rounded corners (needs a translucent popup)."""
    menu = QMenu(parent)
    menu.setWindowFlags(
        menu.windowFlags()
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    return menu


class ScrollPage(QScrollArea):
    """A transparent, smoothly scrolling container for one page's content."""

    def __init__(self, content: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        content.setObjectName("PageContent")
        self.setWidget(content)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        SmoothScroller(self)


class EmptyState(QWidget):
    """A centred icon + title + hint for pages with nothing to show yet."""

    def __init__(self, icon_name: str, title: str, hint: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 28, 20, 28)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._glyph = QPushButton()
        self._glyph.setObjectName("Ghost")
        self._glyph.setEnabled(False)
        self._glyph.setFlat(True)
        icons.bind(self._glyph, icon_name, "text_faint", 40)
        title_label = QLabel(title)
        title_label.setObjectName("EmptyTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_label = QLabel(hint)
        hint_label.setObjectName("Muted")
        hint_label.setWordWrap(True)
        hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._glyph, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        layout.addWidget(hint_label)
