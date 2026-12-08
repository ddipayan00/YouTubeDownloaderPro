"""The quality picker: a drop-in QComboBox with grouped, two-line, badged items.

It keeps QComboBox's whole API (currentText, setCurrentText,
currentTextChanged, setEnabled), so pages swap it in for a plain combo. Section
headers are disabled rows, which QComboBox already skips for keys and the
wheel. Once a video's metadata is known, ``set_video_info`` swaps each hint for
what that preset would really fetch, e.g. "720p · ≈ 48 MB".
"""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPixmap,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QComboBox,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from ..core import formats
from ..core.formats import ALL_PRESETS, QualityPreset
from ..core.tasks import format_bytes
from . import theme

HEADER_ROLE = Qt.ItemDataRole.UserRole + 1
BADGE_ROLE = Qt.ItemDataRole.UserRole + 2
HINT_ROLE = Qt.ItemDataRole.UserRole + 3
SIZE_ROLE = Qt.ItemDataRole.UserRole + 4
DIM_ROLE = Qt.ItemDataRole.UserRole + 5
AUDIO_ROLE = Qt.ItemDataRole.UserRole + 6

_GROUP_ORDER = ("Automatic", "Fixed resolution", "Audio only")
_ROW_H, _HEADER_H, _BADGE_W = 46, 28, 46


def _scaled(base: QFont, factor: float, minimum: float = 7.0) -> QFont:
    """A copy of ``base`` resized by ``factor``, whether it is sized in points or pixels."""
    font = QFont(base)
    if base.pointSizeF() > 0:
        font.setPointSizeF(max(minimum, base.pointSizeF() * factor))
    elif base.pixelSize() > 0:
        font.setPixelSize(max(int(minimum * 1.33), round(base.pixelSize() * factor)))
    return font


def _badge_font(base: QFont) -> QFont:
    font = _scaled(base, 0.72)
    font.setWeight(QFont.Weight.Bold)
    return font


def _badge_colors(badge: str, p: theme.Palette, audio: bool) -> tuple[QColor, QColor]:
    """Fill and text colour for a badge pill; audio gets its own hue."""
    tone = QColor(theme.shift_hue(p.accent, 0.4) if audio else p.accent)
    fill = QColor(tone)
    fill.setAlpha(60 if p.is_dark else 40)
    text = tone.lighter(135) if p.is_dark else tone.darker(115)
    return fill, text


def paint_badge(painter: QPainter, rect: QRectF, badge: str, audio: bool, font: QFont) -> None:
    p = theme.current()
    fill, text = _badge_colors(badge, p, audio)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
    painter.setPen(text)
    painter.setFont(_badge_font(font))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, badge)


def badge_icon(badge: str, audio: bool, font: QFont, ratio: float = 2.0) -> QIcon:
    """The badge as an icon, so the closed combo shows it beside the label."""
    w, h = _BADGE_W - 6, 18
    pm = QPixmap(int(w * ratio), int(h * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_badge(painter, QRectF(0, 0, w, h), badge, audio, font)
    painter.end()
    return QIcon(pm)


class QualityDelegate(QStyledItemDelegate):
    """Paints section headers and two-line preset rows for the popup."""

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        height = _HEADER_H if index.data(HEADER_ROLE) else _ROW_H
        return QSize(max(option.rect.width(), 400), height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        p = theme.current()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(4, 1, -4, -1)
        font = QFont(option.font)

        if index.data(HEADER_ROLE):
            head = _scaled(font, 0.8)
            head.setWeight(QFont.Weight.DemiBold)
            head.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 108)
            painter.setFont(head)
            painter.setPen(QColor(p.text_faint))
            painter.drawText(rect.adjusted(10, 6, 0, 0),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             index.data(Qt.ItemDataRole.DisplayRole).upper())
            painter.restore()
            return

        state = option.state
        if state & QStyle.StateFlag.State_Selected or state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.accent_soft))
            painter.drawRoundedRect(rect, 9, 9)

        dim = bool(index.data(DIM_ROLE))
        badge = index.data(BADGE_ROLE) or ""
        audio = bool(index.data(AUDIO_ROLE))
        badge_rect = QRectF(rect.left() + 8, rect.center().y() - 10, _BADGE_W - 6, 20)
        painter.setOpacity(0.45 if dim else 1.0)
        paint_badge(painter, badge_rect, badge, audio, font)

        size_text = index.data(SIZE_ROLE) or ""
        fm = QFontMetrics(font)
        size_w = fm.horizontalAdvance(size_text) + 12 if size_text else 0
        text_left = badge_rect.right() + 10
        text_rect = QRectF(text_left, rect.top() + 5, rect.right() - text_left - size_w - 6,
                           rect.height() - 10)

        title = QFont(font)
        title.setWeight(QFont.Weight.DemiBold)
        painter.setFont(title)
        painter.setPen(QColor(p.text))
        tfm = QFontMetrics(title)
        label = tfm.elidedText(index.data(Qt.ItemDataRole.DisplayRole), Qt.TextElideMode.ElideRight,
                               int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, label)

        small = _scaled(font, 0.86)
        painter.setFont(small)
        painter.setPen(QColor(p.text_muted))
        sfm = QFontMetrics(small)
        hint = sfm.elidedText(index.data(HINT_ROLE) or "", Qt.TextElideMode.ElideRight,
                              int(text_rect.width()))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, hint)

        if size_text:
            painter.setFont(font)
            painter.setPen(QColor(p.text_muted))
            painter.drawText(rect.adjusted(0, 0, -10, 0),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, size_text)
        painter.restore()



class QualityCombo(QComboBox):
    """Grouped preset picker with badges, hints and per-video size estimates."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("QualityCombo")
        self._model = QStandardItemModel(self)
        self._items: dict[str, QStandardItem] = {}
        self._populate()
        self.setModel(self._model)

        view = QListView()
        view.setObjectName("QualityPopup")
        view.setUniformItemSizes(False)
        view.setMouseTracking(True)
        self.setView(view)
        self.setItemDelegate(QualityDelegate(self))
        self.setIconSize(QSize(_BADGE_W - 6, 18))
        self.setMaxVisibleItems(14)
        self._select_first_preset()
        theme.bus().changed.connect(self._refresh_icons)
        self._refresh_icons()

    # -------------------------------------------------------------- model --
    def _populate(self) -> None:
        groups: dict[str, list[QualityPreset]] = {g: [] for g in _GROUP_ORDER}
        for preset in ALL_PRESETS:
            groups.setdefault(formats.preset_group(preset), []).append(preset)
        for group, presets in groups.items():
            if not presets:
                continue
            header = QStandardItem(group)
            header.setData(True, HEADER_ROLE)
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            self._model.appendRow(header)
            for preset in presets:
                item = QStandardItem(preset.label)
                item.setData(formats.preset_badge(preset), BADGE_ROLE)
                item.setData(formats.preset_hint(preset), HINT_ROLE)
                item.setData(preset.audio_only, AUDIO_ROLE)
                item.setToolTip(formats.preset_hint(preset))
                self._model.appendRow(item)
                self._items[preset.label] = item

    def _select_first_preset(self) -> None:
        if self.currentIndex() >= 0 and not self._is_header(self.currentIndex()):
            return
        for row in range(self._model.rowCount()):
            if not self._is_header(row):
                self.setCurrentIndex(row)
                return

    def _is_header(self, row: int) -> bool:
        item = self._model.item(row)
        return bool(item and item.data(HEADER_ROLE))

    def _refresh_icons(self, *_args) -> None:
        font = self.font()
        ratio = self.devicePixelRatioF() or 1.0
        for item in self._items.values():
            item.setIcon(badge_icon(item.data(BADGE_ROLE), bool(item.data(AUDIO_ROLE)), font,
                                    max(2.0, ratio)))

    # ---------------------------------------------------------------- api --
    def setCurrentText(self, text: str) -> None:  # noqa: N802 - Qt naming
        item = self._items.get(text)
        if item is not None:
            self.setCurrentIndex(item.row())

    def set_video_info(self, info: dict | None) -> None:
        """Show what each preset would fetch for this video, or reset the hints."""
        for preset in ALL_PRESETS:
            item = self._items[preset.label]
            if not info:
                item.setData(formats.preset_hint(preset), HINT_ROLE)
                item.setData("", SIZE_ROLE)
                item.setData(False, DIM_ROLE)
                continue
            est = formats.estimate(info, preset)
            height = formats.preset_height(preset)
            if preset.audio_only:
                hint = formats.preset_hint(preset)
            elif est.capped:
                hint = f"Not offered · tops out at {est.height}p"
            elif est.height and height:
                codec = "VP9 or AV1" if height > 1080 else "H.264"
                hint = f"Downloads {est.height}p · {codec}"
            elif est.height:
                hint = f"Downloads {est.height}p"
            else:
                hint = formats.preset_hint(preset)
            item.setData(hint, HINT_ROLE)
            sized = est.size_bytes and not est.capped
            item.setData(f"≈ {format_bytes(est.size_bytes)}" if sized else "", SIZE_ROLE)
            item.setData(est.capped, DIM_ROLE)

    def showPopup(self) -> None:  # noqa: N802 - Qt naming
        self.view().setMinimumWidth(max(self.width(), 400))
        super().showPopup()
