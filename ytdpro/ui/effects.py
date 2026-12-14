"""Motion and surface effects: the painted backdrop, animated progress, smooth
scrolling, page transitions and toast notifications.

Everything here is about feel. The rule throughout: animate with Qt's animation
framework (which runs on the GUI thread's timer and costs nothing when idle) and
never repaint more than the pixels that changed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme

EASE_OUT = QEasingCurve.Type.OutCubic
EASE_IN_OUT = QEasingCurve.Type.InOutCubic


# ----------------------------------------------------------------------
# backdrop
# ----------------------------------------------------------------------
class GlassBackdrop(QWidget):
    """The window background: a soft gradient with large colour blooms.

    Rendered once per size/theme into a pixmap (at half resolution — it is all
    smooth gradients, so nothing is lost), then simply blitted. During a live
    resize the old pixmap is stretched and the real render is debounced.
    """

    BLOOMS = ((0.10, 0.02, 0.60, "bloom_a"), (0.98, 0.30, 0.55, "bloom_b"),
              (0.45, 1.08, 0.70, "bloom_c"))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._pixmap: QPixmap | None = None
        self._rendered_for: tuple | None = None
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(80)
        self._debounce.timeout.connect(self._rerender)
        theme.bus().changed.connect(lambda _p: self._rerender())

    def _key(self) -> tuple:
        p = theme.current()
        return (self.width(), self.height(), p.name, p.accent_name)

    def _rerender(self) -> None:
        self._pixmap = self.render_backdrop(self.size(), theme.current())
        self._rendered_for = self._key()
        self.update()

    @staticmethod
    def render_backdrop(size: QSize, p: theme.Palette) -> QPixmap:
        w, h = max(2, size.width()), max(2, size.height())
        sw, sh = max(2, w // 2), max(2, h // 2)
        img = QImage(sw, sh, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        base = QLinearGradient(0, 0, 0, sh)
        base.setColorAt(0, QColor(p.bg_top))
        base.setColorAt(1, QColor(p.bg_bottom))
        painter.fillRect(0, 0, sw, sh, base)
        span = max(sw, sh)
        for fx, fy, fr, attr in GlassBackdrop.BLOOMS:
            colour = QColor(getattr(p, attr))
            radius = span * fr
            grad = QRadialGradient(QPointF(sw * fx, sh * fy), radius)
            c0 = QColor(colour)
            c0.setAlphaF(p.bloom_strength)
            c1 = QColor(colour)
            c1.setAlphaF(p.bloom_strength * 0.35)
            c2 = QColor(colour)
            c2.setAlphaF(0.0)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(0.45, c1)
            grad.setColorAt(1.0, c2)
            painter.fillRect(0, 0, sw, sh, grad)
        painter.end()
        return QPixmap.fromImage(
            img.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._pixmap is None:
            self._rerender()
        else:
            self._debounce.start()
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        stale = self._rendered_for != self._key() and not self._debounce.isActive()
        if self._pixmap is None or stale:
            self._rerender()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(self.rect(), self._pixmap)


# ----------------------------------------------------------------------
# progress
# ----------------------------------------------------------------------
class AnimatedProgressBar(QWidget):
    """A slim rounded bar whose value glides instead of jumping.

    ``set_busy(True)`` shows an indeterminate sweep (used while fetching or
    merging). ``tone`` picks the fill colour: accent, success, warning, danger.
    """

    def __init__(self, parent: QWidget | None = None, height: int = 8) -> None:
        super().__init__(parent)
        self._shown = 0.0  # what is painted, 0..100
        self._target = 0.0
        self._busy = False
        self._phase = 0.0
        self._tone = "accent"
        self.setFixedHeight(height)
        self.setMinimumWidth(40)

        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(EASE_OUT)
        self._anim.setDuration(420)
        self._anim.valueChanged.connect(self._on_value)

        self._sweep = QTimer(self)
        self._sweep.setInterval(16)
        self._sweep.timeout.connect(self._advance)

    # public API kept close to QProgressBar's so call sites read naturally
    def value(self) -> int:
        return int(round(self._target))

    def setValue(self, value: float) -> None:  # noqa: N802
        self.set_percent(value)

    def set_percent(self, value: float, animate: bool = True) -> None:
        value = max(0.0, min(100.0, float(value)))
        if abs(value - self._target) < 0.05:
            return
        self._target = value
        self._anim.stop()
        if not animate or not self.isVisible() or value < self._shown - 30:
            self._shown = value
            self.update()
            return
        self._anim.setStartValue(self._shown)
        self._anim.setEndValue(value)
        self._anim.start()

    def set_tone(self, tone: str) -> None:
        if tone != self._tone:
            self._tone = tone
            self.update()

    def set_busy(self, busy: bool) -> None:
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._sweep.start()
        else:
            self._sweep.stop()
        self.update()

    def _on_value(self, value) -> None:
        self._shown = float(value)
        self.update()

    def _advance(self) -> None:
        self._phase = (self._phase + 0.012) % 1.0
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._sweep.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        if self._busy:
            self._sweep.start()
        super().showEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        radius = r.height() / 2
        painter.setBrush(QColor(p.track))
        painter.drawRoundedRect(r, radius, radius)

        colour = QColor(getattr(p, self._tone if self._tone != "accent" else "accent"))
        if self._busy:
            seg = r.width() * 0.28
            x = -seg + (r.width() + seg) * QEasingCurve(EASE_IN_OUT).valueForProgress(self._phase)
            clip = QPainterPath()
            clip.addRoundedRect(r, radius, radius)
            painter.setClipPath(clip)
            grad = QLinearGradient(x, 0, x + seg, 0)
            c_clear = QColor(colour)
            c_clear.setAlpha(0)
            grad.setColorAt(0, c_clear)
            grad.setColorAt(0.5, colour)
            grad.setColorAt(1, c_clear)
            painter.setBrush(grad)
            painter.drawRect(QRectF(x, 0, seg, r.height()))
            return

        if self._shown <= 0:
            return
        width = max(r.height(), r.width() * self._shown / 100.0)
        fill = QRectF(0, 0, width, r.height())
        grad = QLinearGradient(0, 0, width, 0)
        light = QColor(colour).lighter(118)
        grad.setColorAt(0, colour)
        grad.setColorAt(1, light)
        painter.setBrush(grad)
        painter.drawRoundedRect(fill, radius, radius)


# ----------------------------------------------------------------------
# smooth wheel scrolling
# ----------------------------------------------------------------------
class SmoothScroller(QObject):
    """Turns notched mouse-wheel steps into an eased glide.

    Touchpads and high-resolution wheels already send pixel deltas and are
    passed straight through. At either end of the range the event is released
    so an outer scroll area can take over.
    """

    STEP_PX = 110

    def __init__(self, area: QAbstractScrollArea, duration: int = 300) -> None:
        super().__init__(area)
        self._bar = area.verticalScrollBar()
        self._anim = QPropertyAnimation(self._bar, b"value", self)
        self._anim.setEasingCurve(EASE_OUT)
        self._anim.setDuration(duration)
        self._target = self._bar.value()
        area.viewport().installEventFilter(self)

    def eventFilter(self, _obj, event) -> bool:  # noqa: N802
        if event.type() != QEvent.Type.Wheel:
            return False
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return False
        if not event.pixelDelta().isNull():
            self._anim.stop()
            return False
        dy = event.angleDelta().y()
        if dy == 0:
            return False
        bar = self._bar
        running = self._anim.state() == QPropertyAnimation.State.Running
        start = self._target if running else bar.value()
        target = max(bar.minimum(), min(bar.maximum(), round(start - dy / 120 * self.STEP_PX)))
        if target == bar.value() and not running:
            return False  # at the edge: let the parent scroll
        self._target = target
        self._anim.stop()
        self._anim.setStartValue(bar.value())
        self._anim.setEndValue(target)
        self._anim.start()
        return True


# ----------------------------------------------------------------------
# page transitions
# ----------------------------------------------------------------------
def fade_in(widget: QWidget, duration: int = 220, offset: int = 0):
    """Fade (and optionally lift) a widget into view, then drop the effect.

    Returns the running animation group so a caller can stop it early.
    """
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE_OUT)
    group = QParallelAnimationGroup(widget)
    group.addAnimation(anim)
    if offset:
        end = widget.pos()
        slide = QPropertyAnimation(widget, b"pos", widget)
        slide.setDuration(duration)
        slide.setStartValue(end + QPoint(0, offset))
        slide.setEndValue(end)
        slide.setEasingCurve(EASE_OUT)
        group.addAnimation(slide)

    def done() -> None:
        # An opacity effect renders through an offscreen buffer; remove it so
        # the widget goes back to direct, cheap painting.
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    group.finished.connect(done)
    group.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
    return group


class FadeStack(QStackedWidget):
    """A stacked widget that fades pages in.

    Pages are only faded, never slid: moving a page pushes it partly outside the
    stack, where it overlapped the header and backdrop, and two quick switches
    could leave it parked a few pixels off its slot. A switch also finishes the
    previous fade first, so two effects never stack on one page.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fade = None
        self._faded: QWidget | None = None

    def _finish_fade(self) -> None:
        if self._fade is not None:
            # DeleteWhenStopped: the group may already be finished and deleted.
            with contextlib.suppress(RuntimeError):
                self._fade.stop()
            self._fade = None
        page = self._faded
        if page is not None:
            page.setGraphicsEffect(None)
            page.setGeometry(self.contentsRect())
            self._faded = None

    def set_current_animated(self, index: int) -> None:
        self._finish_fade()
        if index == self.currentIndex() or not (0 <= index < self.count()):
            self.setCurrentIndex(index)
            return
        self.setCurrentIndex(index)
        page = self.currentWidget()
        if self.isVisible():
            self._faded = page
            self._fade = fade_in(page, duration=180)


# ----------------------------------------------------------------------
# toasts
# ----------------------------------------------------------------------
@dataclass
class ToastSpec:
    """Something a page wants to tell the user, without a blocking dialog."""

    kind: str  # info | success | warning | error
    title: str
    message: str = ""
    action_text: str = ""
    action: Callable[[], None] | None = None
    timeout_ms: int = 0  # 0 = pick by kind


_KIND_ICON = {"info": ("info", "accent"), "success": ("check-circle", "success"),
              "warning": ("alert", "warning"), "error": ("error", "danger")}


class Toast(QWidget):
    closed = Signal(object)

    def __init__(self, spec: ToastSpec, parent: QWidget) -> None:
        super().__init__(parent)
        self.spec = spec
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 14)  # room for the shadow

        # The shadow is painted by this widget (see paintEvent): a drop-shadow
        # effect nested inside the fade's opacity effect makes Qt fight over
        # the paint device.
        body = QFrame()
        body.setObjectName("ToastBody")
        self._body = body
        outer.addWidget(body)

        row = QHBoxLayout(body)
        row.setContentsMargins(14, 12, 10, 12)
        row.setSpacing(12)

        icon_name, role = _KIND_ICON.get(spec.kind, _KIND_ICON["info"])
        glyph = QLabel()
        glyph.setPixmap(icons.pixmap(icon_name, getattr(theme.current(), role), 22))
        glyph.setAlignment(Qt.AlignmentFlag.AlignTop)
        row.addWidget(glyph, 0, Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        title = QLabel(spec.title)
        title.setObjectName("ToastTitle")
        title.setWordWrap(True)
        texts.addWidget(title)
        if spec.message:
            msg = QLabel(spec.message)
            msg.setObjectName("ToastText")
            msg.setWordWrap(True)
            msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            texts.addWidget(msg)
        if spec.action_text and spec.action:
            action = QPushButton(spec.action_text)
            action.setObjectName("Link")
            action.setCursor(Qt.CursorShape.PointingHandCursor)
            action.clicked.connect(self._run_action)
            holder = QHBoxLayout()
            holder.setContentsMargins(0, 4, 0, 0)
            holder.addWidget(action)
            holder.addStretch(1)
            texts.addLayout(holder)
        row.addLayout(texts, 1)

        close = QPushButton()
        close.setObjectName("Ghost")
        close.setFixedSize(26, 26)
        close.setStyleSheet("padding: 0px; border-radius: 13px;")
        close.setIcon(icons.icon("close", theme.current().text_muted, 14))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.dismiss)
        row.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)

        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)

        timeout = spec.timeout_ms or {"error": 9000, "warning": 6500}.get(spec.kind, 4500)
        if spec.action:
            timeout = max(timeout, 8000)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(timeout)
        self._timer.timeout.connect(self.dismiss)
        self._closing = False

    def paintEvent(self, _event) -> None:  # noqa: N802 — soft, cheap shadow
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        base = 34 if theme.current().is_dark else 16
        rect = QRectF(self._body.geometry())
        for i in range(8, 0, -1):
            painter.setBrush(QColor(0, 0, 0, max(1, base // (i + 1))))
            r = rect.adjusted(-i, -i + 4, i, i + 4)
            painter.drawRoundedRect(r, 16 + i, 16 + i)

    def _run_action(self) -> None:
        if self.spec.action:
            self.spec.action()
        self.dismiss()

    def appear(self) -> None:
        anim = QPropertyAnimation(self._opacity, b"opacity", self)
        anim.setDuration(240)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(EASE_OUT)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        self._timer.start()

    def enterEvent(self, event) -> None:  # noqa: N802 — hovering pauses the timer
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if not self._closing:
            self._timer.start(2500)
        super().leaveEvent(event)

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._timer.stop()
        anim = QPropertyAnimation(self._opacity, b"opacity", self)
        anim.setDuration(180)
        anim.setStartValue(self._opacity.opacity())
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.finished.connect(lambda: self.closed.emit(self))
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


class ToastHost(QObject):
    """Stacks toasts in the bottom-right corner of ``parent`` and keeps them placed."""

    MAX = 4
    WIDTH = 380
    MARGIN = 14

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._parent = parent
        self._toasts: list[Toast] = []
        parent.installEventFilter(self)

    def show(self, spec: ToastSpec) -> Toast:
        while len(self._toasts) >= self.MAX:
            oldest = self._toasts.pop(0)
            oldest.deleteLater()
        toast = Toast(spec, self._parent)
        toast.closed.connect(self._remove)
        width = min(self.WIDTH, self._parent.width() - 2 * self.MARGIN)
        toast.setFixedWidth(max(220, width))
        toast.adjustSize()
        self._toasts.append(toast)
        self._layout(animate_new=toast)
        toast.show()
        toast.raise_()
        toast.appear()
        return toast

    def _remove(self, toast: Toast) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
        toast.deleteLater()
        self._layout()

    def _layout(self, animate_new: Toast | None = None) -> None:
        bottom = self._parent.height() - self.MARGIN + 10
        for toast in reversed(self._toasts):
            toast.adjustSize()
            x = self._parent.width() - toast.width() - self.MARGIN + 10
            y = bottom - toast.height()
            target = QPoint(x, y)
            if toast is animate_new:
                toast.move(target + QPoint(0, 24))
            anim = QPropertyAnimation(toast, b"pos", toast)
            anim.setDuration(260)
            anim.setEndValue(target)
            anim.setEasingCurve(EASE_OUT)
            anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
            bottom = y + 6

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._parent and event.type() == QEvent.Type.Resize:
            for toast in self._toasts:
                width = min(self.WIDTH, self._parent.width() - 2 * self.MARGIN)
                toast.setFixedWidth(max(220, width))
            self._layout()
        return False
