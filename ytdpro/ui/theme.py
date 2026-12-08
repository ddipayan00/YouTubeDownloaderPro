"""Glass palettes, accent colours and the Qt stylesheet built from them.

The look: translucent, softly lit surfaces floating over a painted gradient
backdrop. Everything visual is derived from one :class:`Palette`, which is
built from a light/dark mode plus an accent colour.

``current()`` returns the active palette so custom-painted widgets can read it
at paint time; ``bus().changed`` fires when the theme changes for anything that
caches colours.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

# name -> (accent used on light surfaces, accent used on dark surfaces)
ACCENTS: dict[str, tuple[str, str]] = {
    "Blue": ("#0a6cff", "#3d8bff"),
    "Violet": ("#7346f0", "#9b7bff"),
    "Pink": ("#d63384", "#ff5ca8"),
    "Red": ("#e5383b", "#ff5a5f"),
    "Orange": ("#e2700b", "#ff9a3d"),
    "Green": ("#1b9a55", "#34c77b"),
    "Teal": ("#0b93a3", "#2ec4d4"),
}
DEFAULT_ACCENT = "Blue"


# ----------------------------------------------------------------------
# colour helpers (pure Python, no Qt needed)
# ----------------------------------------------------------------------
def _rgb(hex6: str) -> tuple[int, int, int]:
    h = hex6.lstrip("#")[-6:]
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex(r: float, g: float, b: float) -> str:
    return "#{:02x}{:02x}{:02x}".format(*(max(0, min(255, round(c))) for c in (r, g, b)))


def alpha(hex6: str, a: float) -> str:
    """'#rrggbb' + opacity 0..1 -> Qt's '#aarrggbb'."""
    r, g, b = _rgb(hex6)
    return f"#{max(0, min(255, round(a * 255))):02x}{r:02x}{g:02x}{b:02x}"


def mix(c1: str, c2: str, t: float) -> str:
    """Linear blend: t=0 gives c1, t=1 gives c2."""
    a, b = _rgb(c1), _rgb(c2)
    return _hex(*(x + (y - x) * t for x, y in zip(a, b, strict=True)))


def shift_hue(hex6: str, turns: float, sat: float = 1.0, light: float = 1.0) -> str:
    r, g, b = (c / 255 for c in _rgb(hex6))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb((h + turns) % 1.0, min(1.0, lum * light), min(1.0, s * sat))
    return _hex(r * 255, g * 255, b * 255)


# ----------------------------------------------------------------------
# palette
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Palette:
    name: str  # "light" / "dark"
    accent_name: str
    is_dark: bool
    # backdrop
    bg_top: str
    bg_bottom: str
    bloom_a: str
    bloom_b: str
    bloom_c: str
    bloom_strength: float
    # glass surfaces (#aarrggbb)
    glass_top: str
    glass_bottom: str
    glass_border: str
    glass_highlight: str
    panel: str
    panel_solid: str
    # controls
    field: str
    field_hover: str
    field_focus: str
    field_border: str
    hover: str
    pressed: str
    separator: str
    alt_row: str
    scroll_handle: str
    scroll_handle_hover: str
    # text
    text: str
    text_muted: str
    text_faint: str
    # accent + status
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft: str
    accent_text: str
    success: str
    warning: str
    danger: str
    track: str

    @property
    def window(self) -> str:  # kept for older call sites
        return self.bg_bottom


def build_palette(dark: bool, accent_name: str = DEFAULT_ACCENT) -> Palette:
    light_acc, dark_acc = ACCENTS.get(accent_name, ACCENTS[DEFAULT_ACCENT])
    accent = dark_acc if dark else light_acc
    if accent_name not in ACCENTS:
        accent_name = DEFAULT_ACCENT

    if dark:
        white = "#ffffff"
        return Palette(
            name="dark",
            accent_name=accent_name,
            is_dark=True,
            bg_top="#10131a",
            bg_bottom="#0b0d12",
            bloom_a=accent,
            bloom_b=shift_hue(accent, 0.13, light=0.95),
            bloom_c=shift_hue(accent, -0.16, light=0.9),
            bloom_strength=0.34,
            glass_top=alpha(white, 0.085),
            glass_bottom=alpha(white, 0.05),
            glass_border=alpha(white, 0.09),
            glass_highlight=alpha(white, 0.16),
            panel=alpha("#1a1e27", 0.94),
            panel_solid="#1b1f28",
            field=alpha(white, 0.06),
            field_hover=alpha(white, 0.09),
            field_focus=alpha(white, 0.10),
            field_border=alpha(white, 0.10),
            hover=alpha(white, 0.07),
            pressed=alpha(white, 0.12),
            separator=alpha(white, 0.08),
            alt_row=alpha(white, 0.022),
            scroll_handle=alpha(white, 0.20),
            scroll_handle_hover=alpha(white, 0.34),
            text="#f2f4f8",
            text_muted="#a3abba",
            text_faint="#6f7889",
            accent=accent,
            accent_hover=mix(accent, white, 0.14),
            accent_pressed=mix(accent, "#000000", 0.15),
            accent_soft=alpha(accent, 0.22),
            accent_text="#ffffff",
            success="#34c77b",
            warning="#f5b83d",
            danger="#ff6b6b",
            track=alpha(white, 0.09),
        )

    ink = "#0d1117"
    white = "#ffffff"
    return Palette(
        name="light",
        accent_name=accent_name,
        is_dark=False,
        bg_top="#f3f5fa",
        bg_bottom="#e8ecf3",
        bloom_a=accent,
        bloom_b=shift_hue(accent, 0.13),
        bloom_c=shift_hue(accent, -0.16),
        bloom_strength=0.22,
        glass_top=alpha(white, 0.78),
        glass_bottom=alpha(white, 0.60),
        glass_border=alpha(ink, 0.07),
        glass_highlight=alpha(white, 0.95),
        panel=alpha("#fbfcfe", 0.96),
        panel_solid="#fbfcfe",
        field=alpha(white, 0.70),
        field_hover=alpha(white, 0.92),
        field_focus=alpha(white, 1.0),
        field_border=alpha(ink, 0.10),
        hover=alpha(ink, 0.05),
        pressed=alpha(ink, 0.09),
        separator=alpha(ink, 0.07),
        alt_row=alpha(ink, 0.018),
        scroll_handle=alpha(ink, 0.20),
        scroll_handle_hover=alpha(ink, 0.34),
        text="#11151c",
        text_muted="#5a6373",
        text_faint="#8a93a3",
        accent=accent,
        accent_hover=mix(accent, white, 0.12),
        accent_pressed=mix(accent, "#000000", 0.14),
        accent_soft=alpha(accent, 0.14),
        accent_text="#ffffff",
        success="#1b9a55",
        warning="#b7791f",
        danger="#d93d3d",
        track=alpha(ink, 0.08),
    )


# Back-compat names used by older code and tests.
DARK = build_palette(True)
LIGHT = build_palette(False)


def palette_for(name: str, accent: str = DEFAULT_ACCENT) -> Palette:
    return build_palette(name != "light", accent)


# ----------------------------------------------------------------------
# active theme + change notifications
# ----------------------------------------------------------------------
_current: Palette = DARK
_bus = None


def current() -> Palette:
    return _current


def bus():
    """A QObject whose ``changed(object)`` signal carries the new Palette."""
    global _bus
    if _bus is None:
        from PySide6.QtCore import QObject, Signal

        class _ThemeBus(QObject):
            changed = Signal(object)

        _bus = _ThemeBus()
    return _bus


def system_prefers_dark() -> bool:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except Exception:  # very old Qt or no application yet
        pass
    return True


def resolve(mode: str, accent: str) -> Palette:
    """Turn a theme mode ('system'/'light'/'dark') + accent into a Palette."""
    dark = system_prefers_dark() if mode == "system" else mode != "light"
    return build_palette(dark, accent)


def apply(app, palette: Palette) -> None:
    """Make ``palette`` the app-wide theme: stylesheet, QPalette, and notify listeners."""
    global _current
    _current = palette
    from . import icons

    apply_qt_palette(app, palette)
    app.setStyleSheet(stylesheet(palette))
    icons.refresh()
    bus().changed.emit(palette)


# ----------------------------------------------------------------------
# stylesheet
# ----------------------------------------------------------------------
def stylesheet(p: Palette) -> str:
    """The whole app's QSS, generated from one palette."""
    from . import icons

    chevron_down = icons.icon_file("chevron-down", p.text_muted)
    chevron_up = icons.icon_file("chevron-up", p.text_muted)
    check = icons.icon_file("check", p.accent_text)
    glass = (
        f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p.glass_top}, stop:1 {p.glass_bottom})"
    )
    primary = (
        f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {p.accent_hover}, stop:1 {p.accent})"
    )
    mono = '"JetBrains Mono", "Cascadia Mono", "SF Mono", Menlo, "DejaVu Sans Mono", monospace'

    return f"""
    QWidget {{
        color: {p.text};
        font-size: 13px;
    }}
    QMainWindow, QDialog, QMessageBox {{
        background-color: {p.bg_bottom};
    }}
    QLabel, QCheckBox, QRadioButton {{
        background: transparent;
    }}
    QToolTip {{
        background-color: {p.panel_solid};
        color: {p.text};
        border: 1px solid {p.glass_border};
        border-radius: 8px;
        padding: 6px 8px;
    }}

    /* ---- Transparent containers over the backdrop ------------------ */
    QScrollArea, QScrollArea > QWidget > QWidget, QStackedWidget,
    QWidget#PageContent, QWidget#Transparent {{
        background: transparent;
        border: none;
    }}

    /* ---- Glass surfaces ------------------------------------------- */
    QFrame#Card {{
        background: {glass};
        border: 1px solid {p.glass_border};
        border-top: 1px solid {p.glass_highlight};
        border-radius: 18px;
    }}
    QFrame#Sidebar {{
        background: {glass};
        border: 1px solid {p.glass_border};
        border-top: 1px solid {p.glass_highlight};
        border-radius: 20px;
    }}
    QFrame#ToastBody {{
        background: {p.panel};
        border: 1px solid {p.glass_border};
        border-top: 1px solid {p.glass_highlight};
        border-radius: 16px;
    }}
    QFrame#Chip {{
        background: {p.field};
        border: 1px solid {p.field_border};
        border-radius: 11px;
    }}
    QFrame#Separator {{
        background: {p.separator};
        border: none;
        max-height: 1px;
        min-height: 1px;
    }}

    /* ---- Typography ----------------------------------------------- */
    QLabel#PageTitle {{
        font-size: 26px;
        font-weight: 700;
    }}
    QLabel#PageSubtitle, QLabel#Muted {{
        color: {p.text_muted};
    }}
    QLabel#Faint {{
        color: {p.text_faint};
        font-size: 12px;
    }}
    QLabel#ChipText {{
        color: {p.text_muted};
        font-size: 12px;
        font-weight: 500;
    }}
    QLabel#SectionTitle {{
        font-size: 15px;
        font-weight: 600;
    }}
    QLabel#FieldLabel {{
        color: {p.text_muted};
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#AppName {{
        font-size: 15px;
        font-weight: 700;
    }}
    QLabel#VideoTitle {{
        font-size: 17px;
        font-weight: 600;
    }}
    QLabel#StatValue {{
        font-size: 16px;
        font-weight: 600;
    }}
    QLabel#StatLabel {{
        color: {p.text_faint};
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 1px;
    }}
    QLabel#ToastTitle {{
        font-weight: 600;
    }}
    QLabel#ToastText {{
        color: {p.text_muted};
    }}
    QLabel#EmptyTitle {{
        font-size: 16px;
        font-weight: 600;
    }}

    /* ---- Inputs --------------------------------------------------- */
    QLineEdit, QComboBox, QSpinBox {{
        background-color: {p.field};
        border: 1px solid {p.field_border};
        border-radius: 12px;
        padding: 8px 12px;
        min-height: 20px;
        selection-background-color: {p.accent};
        selection-color: {p.accent_text};
    }}
    QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{
        background-color: {p.field_hover};
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {p.accent};
        background-color: {p.field_focus};
    }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
        color: {p.text_faint};
    }}
    QLineEdit[readOnly="true"] {{
        color: {p.text_muted};
    }}
    QLineEdit#UrlField {{
        font-size: 14px;
        padding: 10px 14px;
        border-radius: 14px;
    }}
    QLineEdit#SearchField {{
        border-radius: 15px;
        padding: 6px 12px;
    }}
    QComboBox {{
        padding-right: 30px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: center right;
        border: none;
        width: 28px;
    }}
    QComboBox::down-arrow {{
        image: url("{chevron_down}");
        width: 12px;
        height: 12px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p.panel_solid};
        border: 1px solid {p.glass_border};
        border-radius: 10px;
        padding: 4px;
        selection-background-color: {p.accent_soft};
        selection-color: {p.text};
        outline: none;
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 28px;
        padding: 0 8px;
        border-radius: 6px;
    }}
    QSpinBox {{
        padding-right: 28px;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        subcontrol-origin: border;
        width: 24px;
        border: none;
        background: transparent;
    }}
    QSpinBox::up-button {{
        subcontrol-position: top right;
        margin: 3px 4px 0 0;
    }}
    QSpinBox::down-button {{
        subcontrol-position: bottom right;
        margin: 0 4px 3px 0;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
        background: {p.hover};
        border-radius: 6px;
    }}
    QSpinBox::up-arrow {{
        image: url("{chevron_up}");
        width: 10px;
        height: 10px;
    }}
    QSpinBox::down-arrow {{
        image: url("{chevron_down}");
        width: 10px;
        height: 10px;
    }}

    /* ---- Buttons -------------------------------------------------- */
    QPushButton {{
        background-color: {p.field};
        border: 1px solid {p.field_border};
        border-radius: 12px;
        padding: 8px 16px;
        min-height: 20px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p.field_hover};
    }}
    QPushButton:pressed {{
        background-color: {p.pressed};
    }}
    QPushButton:disabled {{
        color: {p.text_faint};
        background-color: transparent;
    }}
    QPushButton#Primary {{
        background: {primary};
        color: {p.accent_text};
        border: 1px solid {p.accent};
        font-weight: 600;
        padding: 8px 20px;
    }}
    QPushButton#Primary:hover {{
        background: {p.accent_hover};
        border-color: {p.accent_hover};
    }}
    QPushButton#Primary:pressed {{
        background: {p.accent_pressed};
        border-color: {p.accent_pressed};
    }}
    QPushButton#Primary:disabled {{
        background: {p.field};
        border-color: {p.field_border};
        color: {p.text_faint};
    }}
    QPushButton#Ghost {{
        background: transparent;
        border: 1px solid transparent;
        color: {p.text_muted};
        padding: 7px 12px;
    }}
    QPushButton#Ghost:hover {{
        background: {p.hover};
        color: {p.text};
    }}
    QPushButton#Ghost:pressed {{
        background: {p.pressed};
    }}
    QPushButton#Ghost:checked {{
        background: {p.accent_soft};
        color: {p.accent};
    }}
    QPushButton#Ghost:disabled {{
        color: {p.text_faint};
    }}
    QPushButton#Danger {{
        color: {p.danger};
    }}
    QPushButton#IconButton {{
        padding: 7px;
        min-width: 22px;
        border-radius: 12px;
    }}
    QPushButton#Link {{
        background: transparent;
        border: none;
        color: {p.accent};
        font-weight: 600;
        padding: 4px 8px;
    }}
    QPushButton#Link:hover {{
        background: {p.accent_soft};
        border-radius: 8px;
    }}
    QToolButton#NavItem {{
        background: transparent;
        border: none;
        border-radius: 12px;
        padding: 9px 12px;
        color: {p.text_muted};
        font-weight: 500;
        text-align: left;
    }}
    QToolButton#NavItem:hover {{
        background: {p.hover};
        color: {p.text};
    }}
    QToolButton#NavItem:checked {{
        background: transparent;
        color: {p.text};
        font-weight: 600;
    }}

    /* ---- Check boxes ---------------------------------------------- */
    QCheckBox {{
        spacing: 8px;
    }}
    QCheckBox::indicator, QTableView::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 5px;
        border: 1px solid {p.field_border};
        background: {p.field_hover};
    }}
    QCheckBox::indicator:hover, QTableView::indicator:hover {{
        border-color: {p.accent};
    }}
    QCheckBox::indicator:checked, QTableView::indicator:checked {{
        background: {p.accent};
        border-color: {p.accent};
        image: url("{check}");
    }}

    /* ---- Table ---------------------------------------------------- */
    QTableView {{
        background: transparent;
        alternate-background-color: {p.alt_row};
        border: none;
        gridline-color: transparent;
        selection-background-color: {p.accent_soft};
        selection-color: {p.text};
        outline: none;
    }}
    QTableView::item {{
        padding: 0 8px;
        border: none;
    }}
    QTableView::item:selected {{
        background: {p.accent_soft};
        color: {p.text};
    }}
    QHeaderView {{
        background: transparent;
    }}
    QHeaderView::section {{
        background: transparent;
        color: {p.text_faint};
        padding: 8px;
        border: none;
        border-bottom: 1px solid {p.separator};
        font-size: 12px;
        font-weight: 600;
    }}
    QTableCornerButton::section {{
        background: transparent;
        border: none;
    }}

    /* ---- Log view ------------------------------------------------- */
    QPlainTextEdit#Log {{
        background-color: {p.field};
        border: 1px solid {p.glass_border};
        border-radius: 14px;
        padding: 6px 8px;
        color: {p.text_muted};
        font-family: {mono};
        font-size: 11px;
    }}

    /* ---- Menus ---------------------------------------------------- */
    QMenu {{
        background-color: {p.panel_solid};
        border: 1px solid {p.glass_border};
        border-radius: 12px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 7px 18px 7px 12px;
        border-radius: 8px;
        background: transparent;
    }}
    QMenu::item:selected {{
        background: {p.accent_soft};
        color: {p.text};
    }}
    QMenu::separator {{
        height: 1px;
        background: {p.separator};
        margin: 5px 8px;
    }}

    /* ---- Scrollbars: slim, overlay-style -------------------------- */
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 4px 1px 4px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {p.scroll_handle};
        border-radius: 3px;
        min-height: 36px;
        margin: 0 2px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p.scroll_handle_hover};
        border-radius: 4px;
        margin: 0 1px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 1px 4px 1px 4px;
    }}
    QScrollBar::handle:horizontal {{
        background: {p.scroll_handle};
        border-radius: 3px;
        min-width: 36px;
        margin: 2px 0;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {p.scroll_handle_hover};
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

    QSplitter::handle {{ background: transparent; }}
    """


def apply_qt_palette(app, p: Palette) -> None:
    """Tint the widgets Qt draws itself (checkmarks, arrows) to match the theme."""
    from PySide6.QtGui import QColor, QPalette

    role = QPalette.ColorRole
    group = QPalette.ColorGroup
    qp = QPalette()
    qp.setColor(role.Window, QColor(p.bg_bottom))
    qp.setColor(role.WindowText, QColor(p.text))
    qp.setColor(role.Base, QColor(p.panel_solid))
    qp.setColor(role.AlternateBase, QColor(p.panel_solid))
    qp.setColor(role.Text, QColor(p.text))
    qp.setColor(role.Button, QColor(p.panel_solid))
    qp.setColor(role.ButtonText, QColor(p.text))
    qp.setColor(role.Highlight, QColor(p.accent))
    qp.setColor(role.HighlightedText, QColor(p.accent_text))
    qp.setColor(role.ToolTipBase, QColor(p.panel_solid))
    qp.setColor(role.ToolTipText, QColor(p.text))
    qp.setColor(role.PlaceholderText, QColor(p.text_faint))
    qp.setColor(role.Link, QColor(p.accent))
    qp.setColor(group.Disabled, role.Text, QColor(p.text_faint))
    qp.setColor(group.Disabled, role.ButtonText, QColor(p.text_faint))
    qp.setColor(group.Disabled, role.WindowText, QColor(p.text_faint))
    app.setPalette(qp)
