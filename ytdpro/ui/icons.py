"""A small line-icon set, drawn from inline SVG and tinted to the active theme.

No image files ship with the app: each icon is a 24x24 stroke path rendered on
demand. ``bind()`` remembers which widget wears which icon in which colour role,
so ``refresh()`` can re-tint everything when the theme changes.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import weakref
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
    'stroke-linejoin="round">{body}</svg>'
)

PATHS: dict[str, str] = {
    "video": '<rect x="3" y="5" width="18" height="14" rx="3.5"/>'
    '<path d="M10.5 9.2v5.6l4.6-2.8z" fill="{color}" stroke-width="1.2"/>',
    "playlist": '<path d="M4 6h11M4 11h11M4 16h6"/>'
    '<path d="M15 14.2v5.6l4.6-2.8z" fill="{color}" stroke-width="1.2"/>',
    "history": '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1"/><path d="M3.5 4.5v4h4"/>'
    '<path d="M12 8v4.3l3 1.9"/>',
    "settings": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/>'
    '<circle cx="15" cy="7" r="2.2"/><circle cx="9" cy="17" r="2.2"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4'
    'M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4"/>',
    "moon": '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
    "log": '<rect x="3.5" y="4" width="17" height="16" rx="3"/><path d="M7.5 9l2.5 2.5-2.5 2.5'
    'M12.5 15h4"/>',
    "paste": '<rect x="6" y="4.5" width="12" height="16" rx="2.5"/>'
    '<path d="M9.5 4.5V4a1.5 1.5 0 0 1 1.5-1.5h2A1.5 1.5 0 0 1 14.5 4v.5"/>'
    '<path d="M9.5 11h5M9.5 15h3"/>',
    "folder": '<path d="M3.5 7.5A2.5 2.5 0 0 1 6 5h3.5l2 2.2H18a2.5 2.5 0 0 1 2.5 2.5V17'
    'A2.5 2.5 0 0 1 18 19.5H6A2.5 2.5 0 0 1 3.5 17z"/>',
    "download": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5"/><path d="M5 19.5h14"/>',
    "close": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
    "retry": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/>'
    '<path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    "check": '<path d="M5.5 12.5l4 4 9-9.5"/>',
    "check-circle": '<circle cx="12" cy="12" r="8.5"/><path d="M8.3 12.3l2.6 2.6 5-5.3"/>',
    "alert": '<path d="M12 4l9 15.5H3z"/><path d="M12 10v4.2M12 17h.01"/>',
    "error": '<circle cx="12" cy="12" r="8.5"/><path d="M9.2 9.2l5.6 5.6M14.8 9.2l-5.6 5.6"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
    "trash": '<path d="M4.5 7h15M10 4h4M6.5 7l.9 11.2A2 2 0 0 0 9.4 20h5.2a2 2 0 0 0 2-1.8'
    'L17.5 7"/>',
    "open": '<path d="M14 4.5h5.5V10M19.5 4.5L11 13"/><path d="M18 14v3.5a2 2 0 0 1-2 2H6.5'
    'a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2H10"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2.5"/>'
    '<path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="3"/>',
    "pause": '<rect x="6.5" y="5" width="3.6" height="14" rx="1.4"/>'
    '<rect x="13.9" y="5" width="3.6" height="14" rx="1.4"/>',
    "play": '<path d="M8 5.5v13l10.5-6.5z"/>',
    "chevron-down": '<path d="M6.5 9.5l5.5 5.5 5.5-5.5"/>',
    "chevron-up": '<path d="M6.5 14.5L12 9l5.5 5.5"/>',
    "select-all": '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8.3 12.3l2.6 2.6 '
    '5-5.3"/>',
    "select-none": '<rect x="4" y="4" width="16" height="16" rx="4"/>',
}


def svg(name: str, color: str, width: float = 1.8) -> str:
    body = PATHS[name].replace("{color}", color)
    return _SVG.format(color=color, width=width, body=body)


def _dpr() -> float:
    app = QGuiApplication.instance()
    screen = app.primaryScreen() if app else None
    return max(1.0, screen.devicePixelRatio() if screen else 1.0)


@lru_cache(maxsize=512)
def pixmap(name: str, color: str, size: int = 18, dpr: float = 0.0) -> QPixmap:
    dpr = dpr or _dpr()
    side = max(1, round(size * dpr))
    pm = QPixmap(side, side)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg(name, color).encode()))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, side, side))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str, size: int = 18, disabled_color: str | None = None) -> QIcon:
    ic = QIcon()
    ic.addPixmap(pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(pixmap(name, color, size), QIcon.Mode.Active, QIcon.State.Off)
    if disabled_color:
        ic.addPixmap(pixmap(name, disabled_color, size), QIcon.Mode.Disabled, QIcon.State.Off)
    return ic


def icon_file(name: str, color: str, size: int = 24) -> str:
    """Write a tinted icon to a cache file, for stylesheet ``image: url(...)`` use."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    folder = Path(tempfile.gettempdir()) / f"ytdpro-icons-{uid}"
    digest = hashlib.sha1(f"{name}{color}{size}".encode()).hexdigest()[:10]
    target = folder / f"{name}-{digest}.svg"
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        target.write_text(svg(name, color, width=2.4), encoding="utf-8")
    return target.as_posix()


# ----------------------------------------------------------------------
# theme-aware binding
# ----------------------------------------------------------------------
_bound: list[tuple[weakref.ref, str, str, int]] = []


def bind(widget, name: str, role: str = "text_muted", size: int = 18) -> None:
    """Give ``widget`` (anything with setIcon) a themed icon that follows theme changes.

    ``role`` is a Palette attribute name, e.g. 'text', 'text_muted', 'accent'.
    """
    _bound[:] = [b for b in _bound if b[0]() is not None and b[0]() is not widget]
    _bound.append((weakref.ref(widget), name, role, size))
    _apply(widget, name, role, size)


def _apply(widget, name: str, role: str, size: int) -> None:
    from . import theme

    p = theme.current()
    try:
        widget.setIcon(icon(name, getattr(p, role), size, disabled_color=p.text_faint))
        widget.setIconSize(QSize(size, size))
    except RuntimeError:  # the C++ object is already gone
        pass


def refresh() -> None:
    alive = []
    for ref, name, role, size in _bound:
        widget = ref()
        if widget is None:
            continue
        alive.append((ref, name, role, size))
        _apply(widget, name, role, size)
    _bound[:] = alive


# ----------------------------------------------------------------------
# the app icon, painted so it never depends on a file being present
# ----------------------------------------------------------------------
def app_pixmap(size: int = 256, accent: str = "#3d8bff", accent2: str = "#8b5cf6",
               inset: float = 0.06, background: bool = True) -> QPixmap:
    """The app's logo. ``inset`` is the transparent margin, as a fraction of ``size``.

    ``background=False`` draws only the white glyph, for icon formats that put
    their own background behind it (Android's adaptive icons).
    """
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = float(size)
    # The artwork is drawn for a 6% margin; scale it about the centre for others.
    scale = (1 - 2 * inset) / 0.88
    p.translate(s / 2, s / 2)
    p.scale(scale, scale)
    p.translate(-s / 2, -s / 2)
    rect = QRectF(s * 0.06, s * 0.06, s * 0.88, s * 0.88)
    p.setPen(Qt.PenStyle.NoPen)
    if background:
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor(accent2))
        grad.setColorAt(1.0, QColor(accent))
        p.setBrush(grad)
        p.drawRoundedRect(rect, s * 0.24, s * 0.24)
        # soft top sheen
        sheen = QLinearGradient(rect.topLeft(), rect.center())
        sheen.setColorAt(0.0, QColor(255, 255, 255, 70))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(sheen)
        p.drawRoundedRect(rect, s * 0.24, s * 0.24)
    # play triangle + down bar
    path = QPainterPath()
    path.moveTo(QPointF(s * 0.40, s * 0.28))
    path.lineTo(QPointF(s * 0.70, s * 0.46))
    path.lineTo(QPointF(s * 0.40, s * 0.64))
    path.closeSubpath()
    p.setBrush(QColor("#ffffff"))
    p.drawPath(path)
    p.drawRoundedRect(QRectF(s * 0.30, s * 0.72, s * 0.40, s * 0.07), s * 0.035, s * 0.035)
    p.end()
    return pm


def app_icon(accent: str = "#3d8bff", accent2: str = "#8b5cf6") -> QIcon:
    ic = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(app_pixmap(size, accent, accent2))
    return ic
