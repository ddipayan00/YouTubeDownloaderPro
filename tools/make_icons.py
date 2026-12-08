#!/usr/bin/env python3
"""Render the app logo into the icon files each platform's build wants.

    python tools/make_icons.py

writes, into assets/:

* ``icon.ico``  - Windows: 16-256 px, embedded in the .exe by PyInstaller
* ``icon.icns`` - macOS: 16-1024 px, used for the .app bundle
* ``icon.png``  - Linux: 512 px, installed with the .desktop entry

and, into mobile/icons/, the Android launcher icons (square, round and the
adaptive-icon foreground) plus the splash image Briefcase asks for.

The logo is painted in code (``ytdpro.ui.icons.app_pixmap``), so this is the
only place the files come from; rerun it after changing the artwork. ICO and
ICNS are both written by hand as containers of PNG images, which every
supported Windows and macOS version reads.
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QPainter, QPainterPath, QPixmap  # noqa: E402

from ytdpro.ui.icons import app_pixmap  # noqa: E402

ASSETS = ROOT / "assets"
ANDROID = ROOT / "mobile" / "icons"
ANDROID_NAME = "youtubedownloaderpro"
# Must match splash_background_color in mobile/pyproject.toml: Android paints the
# adaptive icon's background and the splash screen in this one flat colour.
ANDROID_BACKGROUND = "#6473fa"

# macOS draws app icons on a grid with a larger margin than other platforms.
MAC_INSET = 0.10

# ICNS entry types that hold PNG data, by pixel size (several sizes repeat,
# once as @1x and once as @2x of a smaller size).
ICNS_TYPES = (
    (b"icp4", 16),
    (b"icp5", 32),
    (b"ic11", 32),
    (b"icp6", 64),
    (b"ic12", 64),
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic13", 256),
    (b"ic09", 512),
    (b"ic14", 512),
    (b"ic10", 1024),
)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def _png(pixmap: QPixmap) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def png_bytes(size: int, inset: float = 0.06) -> bytes:
    return _png(app_pixmap(size, inset=inset))


def round_png(size: int) -> bytes:
    """The logo cropped to a circle, for launchers that ask for a round icon."""
    full = app_pixmap(size, inset=0.0)
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    margin = size * 0.04
    clip.addEllipse(margin, margin, size - 2 * margin, size - 2 * margin)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, full)
    painter.end()
    return _png(out)


def write_android(folder: Path) -> list[Path]:
    """Every icon file Briefcase's Android template asks for."""
    folder.mkdir(parents=True, exist_ok=True)
    written = []

    def save(variant: str, size: int, data: bytes) -> None:
        path = folder / f"{ANDROID_NAME}-{variant}-{size}.png"
        path.write_bytes(data)
        written.append(path)

    for size in (48, 72, 96, 144, 192):
        save("square", size, png_bytes(size, inset=0.04))
        save("round", size, round_png(size))
    # Adaptive foreground: the glyph alone, inside the 66/108 safe zone.
    for size in (108, 162, 216, 324, 432):
        save("adaptive", size, _png(app_pixmap(size, inset=0.17, background=False)))
    # Splash: the glyph, centred on the flat background colour.
    for size in (320, 480, 640, 960, 1280):
        save("square", size, _png(app_pixmap(size, inset=0.25, background=False)))
    return written


def write_ico(path: Path) -> None:
    images = [png_bytes(size) for size in ICO_SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    directory = b""
    for size, data in zip(ICO_SIZES, images, strict=True):
        side = 0 if size >= 256 else size  # 0 means 256 in an ICO directory
        directory += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(header + directory + b"".join(images))


def write_icns(path: Path) -> None:
    cache: dict[int, bytes] = {}
    body = b""
    for kind, size in ICNS_TYPES:
        data = cache.setdefault(size, png_bytes(size, MAC_INSET))
        body += kind + struct.pack(">I", 8 + len(data)) + data
    path.write_bytes(b"icns" + struct.pack(">I", 8 + len(body)) + body)


def main() -> int:
    QGuiApplication(sys.argv[:1])
    ASSETS.mkdir(exist_ok=True)
    write_ico(ASSETS / "icon.ico")
    write_icns(ASSETS / "icon.icns")
    (ASSETS / "icon.png").write_bytes(png_bytes(512))
    for name in ("icon.ico", "icon.icns", "icon.png"):
        print(f"  assets/{name}  ({(ASSETS / name).stat().st_size / 1024:.0f} KB)")
    android = write_android(ANDROID)
    print(f"  mobile/icons/  ({len(android)} Android icons)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
