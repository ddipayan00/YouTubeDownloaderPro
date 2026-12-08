"""The History page: everything downloaded so far, searchable."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QEvent, QModelIndex, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..core.history import HistoryEntry, HistoryStore
from ..core.tasks import format_bytes
from . import icons, theme
from .common import Card, EmptyState, button, make_menu
from .effects import SmoothScroller, ToastSpec
from .widgets import ResponsiveRow

COL_TITLE, COL_QUALITY, COL_SIZE, COL_WHEN = range(4)
HEADERS = ("Title", "Quality", "Size", "Downloaded")


def friendly_time(ts: float, now: datetime | None = None) -> str:
    when = datetime.fromtimestamp(ts)
    now = now or datetime.now()
    delta = now - when
    if delta.total_seconds() < 60:
        return "Just now"
    if delta.total_seconds() < 3600:
        return f"{int(delta.total_seconds() // 60)} min ago"
    if when.date() == now.date():
        return f"Today {when:%H:%M}"
    if (now.date() - when.date()).days == 1:
        return f"Yesterday {when:%H:%M}"
    return f"{when:%d %b %Y}"


class HistoryModel(QAbstractTableModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[HistoryEntry] = []

    def set_entries(self, entries: list[HistoryEntry]) -> None:
        self.beginResetModel()
        self._rows = entries
        self.endResetModel()

    def entry_at(self, row: int) -> HistoryEntry | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008, N802
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation is Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        entry = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{entry.title}\n{entry.path or entry.url}"
        if role == Qt.ItemDataRole.ForegroundRole and col != COL_TITLE:
            from PySide6.QtGui import QColor

            return QColor(theme.current().text_muted)
        if role == Qt.ItemDataRole.ForegroundRole and entry.path and not Path(entry.path).exists():
            from PySide6.QtGui import QColor

            return QColor(theme.current().text_faint)
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (COL_SIZE, COL_WHEN):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == COL_TITLE:
            return entry.title or Path(entry.path).name or entry.url
        if col == COL_QUALITY:
            return entry.quality or "—"
        if col == COL_SIZE:
            return format_bytes(entry.size_bytes)
        if col == COL_WHEN:
            return friendly_time(entry.finished_at)
        return None


class HistoryPage(QWidget):
    toast = Signal(object)

    def __init__(self, store: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = store
        self._model = HistoryModel(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        card = Card()
        header = ResponsiveRow(spacing=10)
        titles = QWidget()
        col = QVBoxLayout(titles)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        title = QLabel("Your downloads")
        title.setObjectName("SectionTitle")
        self.count_label = QLabel()
        self.count_label.setObjectName("Faint")
        col.addWidget(title)
        col.addWidget(self.count_label)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SearchField")
        self.search_edit.setPlaceholderText("Search history")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(140)
        self.search_edit.setMaximumWidth(280)
        self._search_action = self.search_edit.addAction(
            icons.icon("search", theme.current().text_faint, 16),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_edit.textChanged.connect(self.refresh)

        self.clear_button = button("Clear all", icon="trash", kind="Ghost")
        self.clear_button.clicked.connect(self._clear)

        tools = QWidget()
        tools_row = QHBoxLayout(tools)
        tools_row.setContentsMargins(0, 0, 0, 0)
        tools_row.setSpacing(6)
        tools_row.addWidget(self.search_edit, 1)
        tools_row.addWidget(self.clear_button)

        header.add(titles, 1)
        header.add(tools)
        card.add(header)

        self.table = QTableView()
        self.table.setModel(self._model)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(
            lambda idx: self._open_file(self._model.entry_at(idx.row()))
        )
        self.table.setMinimumHeight(300)
        self.table.installEventFilter(self)
        SmoothScroller(self.table)
        hv = self.table.horizontalHeader()
        hv.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        hv.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        hv.setHighlightSections(False)
        self.table.setColumnWidth(COL_QUALITY, 150)
        self.table.setColumnWidth(COL_SIZE, 90)
        self.table.setColumnWidth(COL_WHEN, 130)

        self.empty = EmptyState(
            "history", "Nothing here yet",
            "Finished downloads show up here, so you can find, open or re-share them later.",
        )
        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        card.add(self.stack, 1)

        hint = QLabel("Double-click to open a file · right-click for more")
        hint.setObjectName("Faint")
        card.add(hint)
        outer.addWidget(card, 1)

        theme.bus().changed.connect(self._on_theme)
        self.refresh()

    def _on_theme(self, palette) -> None:
        self._search_action.setIcon(icons.icon("search", palette.text_faint, 16))
        self.table.viewport().update()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.table and event.type() == QEvent.Type.Resize:
            width = event.size().width()
            self.table.setColumnHidden(COL_QUALITY, width < 560)
            self.table.setColumnHidden(COL_SIZE, width < 430)
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    def add(self, entry: HistoryEntry) -> None:
        self._store.add(entry)
        self.refresh()

    def refresh(self) -> None:
        query = self.search_edit.text()
        entries = self._store.search(query)
        self._model.set_entries(entries)
        total = len(self._store)
        if query:
            self.count_label.setText(f"{len(entries)} of {total} match")
        else:
            self.count_label.setText(f"{total} download{'s' if total != 1 else ''}")
        self.stack.setCurrentWidget(self.table if entries or query else self.empty)
        self.clear_button.setEnabled(total > 0)

    def _clear(self) -> None:
        if not len(self._store):
            return
        backup = self._store.entries
        self._store.clear()
        self.refresh()

        def undo() -> None:
            self._store.replace(backup)
            self.refresh()

        self.toast.emit(ToastSpec("info", "History cleared", "Your files were not touched.",
                                  action_text="Undo", action=undo))

    def _open_file(self, entry: HistoryEntry | None) -> None:
        if entry is None:
            return
        if entry.path and Path(entry.path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(entry.path))
        else:
            self.toast.emit(ToastSpec("warning", "File not found",
                                      "It may have been moved or deleted."))

    def _context_menu(self, pos) -> None:
        entry = self._model.entry_at(self.table.indexAt(pos).row())
        if entry is None:
            return
        colour = theme.current().text_muted
        menu = make_menu(self)
        menu.addAction(icons.icon("video", colour, 16), "Open file", lambda: self._open_file(entry))
        if entry.path:
            menu.addAction(
                icons.icon("folder", colour, 16), "Show in folder",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(entry.path).parent))),
            )
        menu.addAction(icons.icon("copy", colour, 16), "Copy video link",
                       lambda: QGuiApplication.clipboard().setText(entry.url))
        menu.addAction(icons.icon("open", colour, 16), "Open in browser",
                       lambda: QDesktopServices.openUrl(QUrl(entry.url)))
        menu.addSeparator()

        def remove() -> None:
            self._store.remove(entry)
            self.refresh()

        menu.addAction(icons.icon("trash", colour, 16), "Remove from history", remove)
        menu.exec(self.table.viewport().mapToGlobal(pos))
