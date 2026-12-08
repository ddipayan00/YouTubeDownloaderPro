"""Custom-painted controls: responsive rows, a segmented control, a toggle switch,
a rounded image and accent swatches. All of them animate their state changes.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme

EASE = QEasingCurve.Type.OutCubic


# ----------------------------------------------------------------------
# responsive layout
# ----------------------------------------------------------------------
class ResponsiveRow(QWidget):
    """A row of items that stacks vertically when there is not room for it.

    The breakpoint is measured, not guessed: while horizontal, the row records
    the width its items want (their size hints, or with ``measure="min"`` their
    minimum sizes); once its own width drops below that it stacks, and it
    un-stacks only when there is that much room again (plus hysteresis).
    """

    stacked_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None, spacing: int = 12,
                 min_breakpoint: int = 0, measure: str = "hint") -> None:
        super().__init__(parent)
        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)
        self._stacked = False
        self._needed = min_breakpoint
        self._min_breakpoint = min_breakpoint
        self._measure_hint = measure == "hint"
        # An explicit minimum width stops the horizontal layout from forcing the
        # window to stay wide; we handle narrow widths by stacking instead.
        self.setMinimumWidth(10)

    @property
    def stacked(self) -> bool:
        return self._stacked

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._layout.addWidget(widget, stretch)
        return widget

    def add_stretch(self, stretch: int = 1) -> None:
        self._layout.addStretch(stretch)

    def add_field(self, label: str, widget: QWidget, stretch: int = 0) -> QWidget:
        """A caption above a control, e.g. 'Quality' over a combo box."""
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        caption = QLabel(label)
        caption.setObjectName("FieldLabel")
        col.addWidget(caption)
        col.addWidget(widget)
        self._layout.addWidget(box, stretch)
        return box

    def _measure(self) -> int:
        size = self._layout.sizeHint() if self._measure_hint else self._layout.minimumSize()
        return max(self._min_breakpoint, size.width())

    def _set_stacked(self, stacked: bool) -> None:
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self._layout.setDirection(
            QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        )
        self.stacked_changed.emit(stacked)

    def resizeEvent(self, event) -> None:  # noqa: N802
        width = event.size().width()
        if not self._stacked:
            self._needed = self._measure()
            if width < self._needed:
                self._set_stacked(True)
        elif width >= self._needed + 16:
            self._set_stacked(False)
        super().resizeEvent(event)


# ----------------------------------------------------------------------
# segmented control
# ----------------------------------------------------------------------
class SegmentedControl(QWidget):
    """A pill of mutually exclusive options with a sliding selection thumb."""

    currentChanged = Signal(int)  # noqa: N815 (Qt naming)

    def __init__(self, options: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._options = list(options)
        self._index = 0
        self._thumb_x = 0.0
        self._hover = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(EASE)
        self._anim.valueChanged.connect(self._on_anim)

    def _seg_width(self) -> float:
        return (self.width() - 6) / max(1, len(self._options))

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        widest = max(fm.horizontalAdvance(o) for o in self._options) + 32
        return QSize(int(widest * len(self._options) + 6), 36)

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def setCurrentIndex(self, index: int, animate: bool = True) -> None:  # noqa: N802
        index = max(0, min(len(self._options) - 1, index))
        if index == self._index:
            return
        self._index = index
        end = float(index)
        if animate and self.isVisible():
            self._anim.stop()
            self._anim.setStartValue(self._thumb_x)
            self._anim.setEndValue(end)
            self._anim.start()
        else:
            self._thumb_x = end
            self.update()
        self.currentChanged.emit(index)

    def _on_anim(self, value) -> None:
        self._thumb_x = float(value)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.setCurrentIndex(int(event.position().x() // max(1.0, self._seg_width())))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        hover = int(event.position().x() // max(1.0, self._seg_width()))
        if hover != self._hover:
            self._hover = hover
            self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = -1
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Left:
            self.setCurrentIndex(self._index - 1)
        elif event.key() == Qt.Key.Key_Right:
            self.setCurrentIndex(self._index + 1)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(p.field_border), 1))
        painter.setBrush(QColor(p.field))
        painter.drawRoundedRect(r, r.height() / 2, r.height() / 2)

        seg = self._seg_width()
        if 0 <= self._hover < len(self._options) and self._hover != self._index:
            hover_rect = QRectF(3 + self._hover * seg, 3, seg, self.height() - 6)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.hover))
            painter.drawRoundedRect(hover_rect, hover_rect.height() / 2, hover_rect.height() / 2)

        thumb = QRectF(3 + self._thumb_x * seg, 3, seg, self.height() - 6)
        border = QColor(p.accent) if self.hasFocus() else QColor(p.field_border)
        painter.setPen(QPen(border, 1))
        painter.setBrush(QColor("#ffffff" if not p.is_dark else "#3a4050"))
        painter.drawRoundedRect(thumb, thumb.height() / 2, thumb.height() / 2)

        for i, label in enumerate(self._options):
            cell = QRectF(3 + i * seg, 0, seg, self.height())
            font = painter.font()
            font.setBold(i == self._index)
            painter.setFont(font)
            painter.setPen(QColor(p.text if i == self._index else p.text_muted))
            painter.drawText(cell, Qt.AlignmentFlag.AlignCenter, label)


# ----------------------------------------------------------------------
# toggle switch
# ----------------------------------------------------------------------
class ToggleSwitch(QAbstractButton):
    """An on/off switch with a gliding knob. Behaves like a checkable button."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(text)
        self.setToolTip(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(EASE)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)

    def setChecked(self, checked: bool) -> None:  # noqa: N802 — no animation for programmatic set
        super().setChecked(checked)
        self._anim.stop()
        self._pos = 1.0 if checked else 0.0
        self.update()

    def _animate(self, checked: bool) -> None:
        if not self.isVisible():
            self._pos = 1.0 if checked else 0.0
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def _on_anim(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _track_size(self) -> QSize:
        return QSize(42, 24)

    def sizeHint(self) -> QSize:  # noqa: N802
        track = self._track_size()
        if not self.text():
            return track
        fm = QFontMetrics(self.font())
        return QSize(track.width() + 10 + fm.horizontalAdvance(self.text()),
                     max(track.height(), fm.height()))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — the label elides when narrow
        return self._track_size()

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track_size()
        top = (self.height() - track.height()) / 2
        rect = QRectF(0.5, top + 0.5, track.width() - 1, track.height() - 1)

        off = QColor(255, 255, 255, 40) if p.is_dark else QColor("#d5dae3")
        on = QColor(p.accent)
        t = self._pos
        colour = QColor(
            round(off.red() + (on.red() - off.red()) * t),
            round(off.green() + (on.green() - off.green()) * t),
            round(off.blue() + (on.blue() - off.blue()) * t),
            round(off.alpha() + (on.alpha() - off.alpha()) * t),
        )
        if not self.isEnabled():
            colour.setAlphaF(colour.alphaF() * 0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)

        d = rect.height() - 4
        x = rect.left() + 2 + (rect.width() - d - 4) * t
        painter.setBrush(QColor(0, 0, 0, 40))
        painter.drawEllipse(QRectF(x, rect.top() + 3, d, d))
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(x, rect.top() + 2, d, d))

        if self.text():
            painter.setPen(QColor(p.text if self.isEnabled() else p.text_faint))
            text_rect = QRectF(track.width() + 10, 0, self.width() - track.width() - 10,
                               self.height())
            text = QFontMetrics(self.font()).elidedText(
                self.text(), Qt.TextElideMode.ElideRight, int(text_rect.width())
            )
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter, text)


# ----------------------------------------------------------------------
# rounded image with fade-in
# ----------------------------------------------------------------------
class RoundedImage(QWidget):
    """Shows a pixmap cropped to a rounded rect; a placeholder until one arrives."""

    def __init__(self, width: int, height: int, radius: int = 12,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(width, height)
        self._radius = radius
        self._pixmap: QPixmap | None = None
        self._opacity = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(320)
        self._anim.setEasingCurve(EASE)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, value) -> None:
        self._opacity = float(value)
        self.update()

    def clear(self) -> None:
        self._pixmap = None
        self.update()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        dpr = self.devicePixelRatioF()
        size = self.size() * dpr
        scaled = pixmap.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
        # centre-crop
        x = max(0, (scaled.width() - size.width()) // 2)
        y = max(0, (scaled.height() - size.height()) // 2)
        cropped = scaled.copy(x, y, size.width(), size.height())
        cropped.setDevicePixelRatio(dpr)
        self._pixmap = cropped
        self._anim.stop()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), self._radius, self._radius)
        painter.setClipPath(path)
        painter.fillRect(self.rect(), QColor(p.field_hover))
        if self._pixmap is not None:
            painter.setOpacity(self._opacity)
            painter.drawPixmap(self.rect(), self._pixmap)
            painter.setOpacity(1.0)
        painter.setClipping(False)
        painter.setPen(QPen(QColor(p.glass_border), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                                self._radius, self._radius)


# ----------------------------------------------------------------------
# accent swatch
# ----------------------------------------------------------------------
class ColorSwatch(QAbstractButton):
    """A round colour button; a ring marks the checked one."""

    def __init__(self, name: str, colour: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self._colour = colour
        self.setCheckable(True)
        self.setToolTip(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(30, 30)

    def set_colour(self, colour: str) -> None:
        self._colour = colour
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        if self.isChecked():
            painter.setPen(QPen(QColor(self._colour), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(c, 13.5, 13.5)
        elif self.underMouse():
            painter.setPen(QPen(QColor(p.field_border), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(c, 13.5, 13.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._colour))
        painter.drawEllipse(c, 9.5, 9.5)

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)
