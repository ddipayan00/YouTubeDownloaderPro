"""Sidebar navigation: a glass panel whose selection pill glides between items,
and which collapses to an icon rail on narrow windows.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme

FULL_WIDTH = 212
COMPACT_WIDTH = 64


class NavButton(QToolButton):
    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NavItem")
        self.full_text = text
        self.icon_name = icon_name
        self.setText(text)
        self.setToolTip(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(40)
        self.busy = False
        self._retint()
        self.toggled.connect(lambda _c: self._retint())

    def _retint(self) -> None:
        icons.bind(self, self.icon_name, "accent" if self.isChecked() else "text_muted", 19)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self.busy:  # a small dot says "work is running here"
            p = theme.current()
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(p.accent))
            if self.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly:
                painter.drawEllipse(QRectF(self.width() - 14, 8, 7, 7))
            else:
                painter.drawEllipse(QRectF(self.width() - 20, self.height() / 2 - 3.5, 7, 7))


class Sidebar(QFrame):
    current_changed = Signal(int)
    log_toggled = Signal(bool)
    theme_clicked = Signal()

    def __init__(self, app_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(FULL_WIDTH)
        self._compact = False
        self._items: list[NavButton] = []
        self._indicator: QRectF | None = None
        self._ind_anim = QVariantAnimation(self)
        self._ind_anim.setDuration(280)
        self._ind_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._ind_anim.valueChanged.connect(self._on_indicator)
        self._width_anim = QVariantAnimation(self)
        self._width_anim.setDuration(240)
        self._width_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._width_anim.valueChanged.connect(lambda w: self.setFixedWidth(int(w)))
        self._width_anim.finished.connect(self._width_done)

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 14, 10, 12)
        self._layout.setSpacing(4)

        brand = QWidget()
        brand_row = QHBoxLayout(brand)
        brand_row.setContentsMargins(6, 0, 0, 10)
        brand_row.setSpacing(10)
        self.logo = QLabel()
        self.logo.setFixedSize(30, 30)
        self.name_label = QLabel(app_name)
        self.name_label.setObjectName("AppName")
        self.name_label.setWordWrap(True)
        brand_row.addWidget(self.logo)
        brand_row.addWidget(self.name_label, 1)
        self._layout.addWidget(brand)
        self._retint_logo(theme.current())

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self._on_clicked)

        self._items_box = QVBoxLayout()
        self._items_box.setSpacing(4)
        self._layout.addLayout(self._items_box)
        self._layout.addStretch(1)

        self.log_button = NavButton("Activity", "log")
        self.log_button.setToolTip("Show the activity log (Ctrl+L)")
        self.log_button.toggled.connect(self.log_toggled)
        self.theme_button = NavButton("Appearance", "moon")
        self.theme_button.setCheckable(False)
        self.theme_button.clicked.connect(self.theme_clicked)
        self._layout.addWidget(self.log_button)
        self._layout.addWidget(self.theme_button)

        theme.bus().changed.connect(self._on_theme)

    # ------------------------------------------------------------------
    def add_item(self, text: str, icon_name: str) -> int:
        btn = NavButton(text, icon_name)
        index = len(self._items)
        self._items.append(btn)
        self._group.addButton(btn, index)
        self._items_box.addWidget(btn)
        if index == 0:
            btn.setChecked(True)
        return index

    def labels(self) -> list[str]:
        return [b.full_text for b in self._items]

    def current_index(self) -> int:
        return self._group.checkedId()

    def set_current(self, index: int) -> None:
        if 0 <= index < len(self._items) and index != self.current_index():
            self._items[index].setChecked(True)
            self._animate_indicator()
            self.current_changed.emit(index)

    def set_busy(self, index: int, busy: bool) -> None:
        if 0 <= index < len(self._items):
            self._items[index].busy = busy
            self._items[index].update()

    def set_theme_hint(self, dark: bool) -> None:
        """The quick theme button shows what it will switch *to*."""
        self.theme_button.icon_name = "sun" if dark else "moon"
        self.theme_button.full_text = "Light mode" if dark else "Dark mode"
        if not self._compact:
            self.theme_button.setText(self.theme_button.full_text)
        self.theme_button.setToolTip(f"{self.theme_button.full_text} (Ctrl+T)")
        self.theme_button._retint()

    def _on_clicked(self, index: int) -> None:
        self._animate_indicator()
        self.current_changed.emit(index)

    # ------------------------------------------------------------------
    # compact rail
    # ------------------------------------------------------------------
    @property
    def compact(self) -> bool:
        return self._compact

    def set_compact(self, compact: bool, animate: bool = True) -> None:
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self._apply_compact_style(True)
        target = COMPACT_WIDTH if compact else FULL_WIDTH
        if animate and self.isVisible():
            self._width_anim.stop()
            self._width_anim.setStartValue(self.width())
            self._width_anim.setEndValue(target)
            self._width_anim.start()
        else:
            self.setFixedWidth(target)
            self._width_done()

    def _width_done(self) -> None:
        if not self._compact:
            self._apply_compact_style(False)
        self._snap_indicator()

    def _apply_compact_style(self, compact: bool) -> None:
        self.name_label.setVisible(not compact)
        style = (Qt.ToolButtonStyle.ToolButtonIconOnly if compact
                 else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for btn in [*self._items, self.log_button, self.theme_button]:
            btn.setToolButtonStyle(style)
            btn.setText("" if compact else btn.full_text)
        self._layout.setContentsMargins(8 if compact else 10, 14, 8 if compact else 10, 12)

    # ------------------------------------------------------------------
    # selection indicator
    # ------------------------------------------------------------------
    def _target_rect(self) -> QRectF | None:
        index = self.current_index()
        if index < 0:
            return None
        return QRectF(self._items[index].geometry())

    def _snap_indicator(self) -> None:
        self._indicator = self._target_rect()
        self.update()

    def _animate_indicator(self) -> None:
        target = self._target_rect()
        if target is None:
            return
        if self._indicator is None or not self.isVisible():
            self._snap_indicator()
            return
        self._ind_anim.stop()
        self._ind_anim.setStartValue(self._indicator)
        self._ind_anim.setEndValue(target)
        self._ind_anim.start()

    def _on_indicator(self, rect) -> None:
        self._indicator = QRectF(rect)
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._ind_anim.state() == QVariantAnimation.State.Running:
            # The rail is changing width mid-glide: aim at where the item is now.
            target = self._target_rect()
            if target is not None:
                self._ind_anim.setEndValue(target)
        else:
            self._snap_indicator()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._snap_indicator()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)  # glass background from the stylesheet
        if self._ind_anim.state() != QVariantAnimation.State.Running:
            target = self._target_rect()
            if target is not None:
                self._indicator = target
        if self._indicator is None:
            return
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(p.accent_soft))
        r = self._indicator
        painter.drawRoundedRect(r, 12, 12)
        bar = QRectF(r.left() + 1, r.center().y() - 8, 3, 16)
        painter.setBrush(QColor(p.accent))
        painter.drawRoundedRect(bar, 1.5, 1.5)

    # ------------------------------------------------------------------
    def _retint_logo(self, p) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        pm = icons.app_pixmap(round(30 * dpr), p.accent, p.bloom_b)
        pm.setDevicePixelRatio(dpr)
        self.logo.setPixmap(pm)

    def _on_theme(self, palette) -> None:
        self._retint_logo(palette)
        for btn in self._items:
            btn._retint()
        self.update()
