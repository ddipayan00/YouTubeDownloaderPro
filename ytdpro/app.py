"""Application entry point."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import QApplication

from .core.engine import describe_js_runtime, find_ffmpeg
from .settings import APP, ORG, Settings
from .ui.main_window import MainWindow


def configure_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(name)s  %(message)s",
    )


UI_FONTS = [
    "Segoe UI Variable Text",
    "Segoe UI",
    "SF Pro Text",
    ".AppleSystemUIFont",
    "Inter",
    "Cantarell",
    "Noto Sans",
    "Ubuntu",
]


def ui_font(fallback: QFont) -> QFont:
    """The platform's modern UI face, at a comfortable size."""
    font = QFont(fallback)
    font.setFamilies([*UI_FONTS, fallback.family()])
    font.setPointSize(10)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def run_self_test(app: QApplication) -> int:
    """Build the window, report the environment, and exit without a main loop.

    Used by CI to prove a packaged build actually starts and can see its own
    bundled ffmpeg — a build that merely compiles is not a build that works.
    """
    from . import __version__

    window = MainWindow(Settings())
    ffmpeg = find_ffmpeg()
    print(f"version      : {__version__}")
    print(f"frozen       : {getattr(sys, 'frozen', False)}")
    print(f"qt style     : {app.style().objectName()}")
    print(f"sections     : {window.section_names()}")
    print(f"ffmpeg       : {ffmpeg or 'NOT FOUND'}")
    print(f"js runtime   : {describe_js_runtime() or 'none found'}")
    # The challenge solver, browser impersonation, and (Linux) the keyring access
    # that decrypts Chrome-family cookies must all be in the build.
    required = ["yt_dlp_ejs", "curl_cffi"] + (["secretstorage"] if sys.platform == "linux"
                                               else [])
    for module in required:
        try:
            __import__(module)
        except ImportError:
            print(f"self-test FAILED: {module} is missing from this build", file=sys.stderr)
            return 1
    print(f"bundled      : {', '.join(required)}")
    # Downloads run in child processes; in a frozen build a child is this very
    # executable, which only works if the entry point calls freeze_support().
    from .core import child

    try:
        answer = child.run_job("self_test", {})
    except Exception as exc:
        print(f"self-test FAILED: download process does not start: {exc}", file=sys.stderr)
        return 1
    print(f"download proc: ok ({answer})")
    if not ffmpeg:
        print("self-test FAILED: no ffmpeg available to this build", file=sys.stderr)
        return 1
    print("self-test OK")
    return 0


DESKTOP_ID = "youtube-downloader-pro"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    configure_logging(verbose="--verbose" in argv)

    # Crisp rendering on fractional scaling (125%, 150%...) instead of rounding.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(argv)
    app.setApplicationName(APP)
    app.setOrganizationName(ORG)
    app.setApplicationDisplayName(APP)
    # Matches the .desktop entry packaging/linux/install.sh creates, so Wayland
    # docks and taskbars show the app's own icon instead of a generic one.
    app.setDesktopFileName(DESKTOP_ID)
    # Fusion is the one style available on every platform, so the stylesheet
    # renders identically on Windows, macOS and Linux.
    app.setStyle("Fusion")
    app.setFont(ui_font(app.font()))

    if "--self-test" in argv:
        return run_self_test(app)

    window = MainWindow(Settings())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
