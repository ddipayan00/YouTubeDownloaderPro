"""Persisted user preferences, backed by QSettings."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from .core.formats import DEFAULT_PRESET_LABEL

ORG = "YTDPro"
APP = "YouTube Downloader Pro"

MIN_PARALLEL = 1
MAX_PARALLEL = 8
DEFAULT_PARALLEL = 3


THEME_MODES = ("system", "light", "dark")


def app_data_dir() -> Path:
    """Per-user folder for the app's own files (history, etc.)."""
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    return Path(location) if location else Path.home() / ".ytdpro"


def default_download_dir() -> str:
    """The OS download folder if there is one, else the home directory."""
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    return location or str(Path.home())


class Settings:
    """Thin typed wrapper so the rest of the app never touches raw QSettings keys."""

    def __init__(self) -> None:
        self._store = QSettings(ORG, APP)

    def _get(self, key: str, default, cast):
        value = self._store.value(key, default)
        try:
            return cast(value)
        except (TypeError, ValueError):
            return default

    @property
    def download_dir(self) -> str:
        return self._get("download_dir", default_download_dir(), str)

    @download_dir.setter
    def download_dir(self, value: str) -> None:
        self._store.setValue("download_dir", value)

    @property
    def quality(self) -> str:
        return self._get("quality", DEFAULT_PRESET_LABEL, str)

    @quality.setter
    def quality(self, value: str) -> None:
        self._store.setValue("quality", value)

    @property
    def max_parallel(self) -> int:
        value = self._get("max_parallel", DEFAULT_PARALLEL, int)
        return max(MIN_PARALLEL, min(MAX_PARALLEL, value))

    @max_parallel.setter
    def max_parallel(self, value: int) -> None:
        self._store.setValue("max_parallel", max(MIN_PARALLEL, min(MAX_PARALLEL, value)))

    def _bool(self, key: str, default: bool) -> bool:
        return bool(self._store.value(key, default, type=bool))

    @property
    def theme_mode(self) -> str:
        """'system', 'light' or 'dark'. Older builds stored only 'theme'."""
        value = self._store.value("theme_mode")
        if value is None:
            value = self._store.value("theme", "system")
        value = str(value)
        return value if value in THEME_MODES else "system"

    @theme_mode.setter
    def theme_mode(self, value: str) -> None:
        self._store.setValue("theme_mode", value if value in THEME_MODES else "system")

    @property
    def accent(self) -> str:
        return self._get("accent", "Blue", str)

    @accent.setter
    def accent(self, value: str) -> None:
        self._store.setValue("accent", value)

    @property
    def speed_limit_kib(self) -> int:
        return max(0, self._get("speed_limit_kib", 0, int))

    @speed_limit_kib.setter
    def speed_limit_kib(self, value: int) -> None:
        self._store.setValue("speed_limit_kib", max(0, int(value)))

    @property
    def embed_metadata(self) -> bool:
        return self._bool("embed_metadata", True)

    @embed_metadata.setter
    def embed_metadata(self, value: bool) -> None:
        self._store.setValue("embed_metadata", bool(value))

    @property
    def embed_subtitles(self) -> bool:
        return self._bool("embed_subtitles", False)

    @embed_subtitles.setter
    def embed_subtitles(self, value: bool) -> None:
        self._store.setValue("embed_subtitles", bool(value))

    @property
    def notify(self) -> bool:
        return self._bool("notify", True)

    @notify.setter
    def notify(self, value: bool) -> None:
        self._store.setValue("notify", bool(value))

    @property
    def watch_clipboard(self) -> bool:
        return self._bool("watch_clipboard", True)

    @watch_clipboard.setter
    def watch_clipboard(self, value: bool) -> None:
        self._store.setValue("watch_clipboard", bool(value))

    @property
    def nav_index(self) -> int:
        return max(0, self._get("nav_index", 0, int))

    @nav_index.setter
    def nav_index(self, value: int) -> None:
        self._store.setValue("nav_index", int(value))

    def download_extras(self):
        """The current user extras as an engine-level DownloadExtras."""
        from .core.engine import DownloadExtras

        return DownloadExtras(
            rate_limit_kib=self.speed_limit_kib,
            embed_metadata=self.embed_metadata,
            embed_subtitles=self.embed_subtitles,
        )

    @property
    def cookies_browser(self) -> str:
        """yt-dlp browser key to read YouTube cookies from, or '' for none."""
        return self._get("cookies_browser", "", str)

    @cookies_browser.setter
    def cookies_browser(self, value: str) -> None:
        self._store.setValue("cookies_browser", value or "")

    @property
    def cookies_file(self) -> str:
        """A Netscape-format cookies.txt, used when no browser is chosen."""
        return self._get("cookies_file", "", str)

    @cookies_file.setter
    def cookies_file(self, value: str) -> None:
        self._store.setValue("cookies_file", value or "")

    def cookie_source(self):
        from .core.engine import CookieSource

        return CookieSource(browser=self.cookies_browser,
                            file="" if self.cookies_browser else self.cookies_file)

    @property
    def playlist_subfolder(self) -> bool:
        return self._store.value("playlist_subfolder", True, type=bool)

    @playlist_subfolder.setter
    def playlist_subfolder(self, value: bool) -> None:
        self._store.setValue("playlist_subfolder", bool(value))

    @property
    def geometry(self):
        """Returns whatever QSettings stored (bytes or QByteArray), or None."""
        return self._store.value("geometry") or None

    @geometry.setter
    def geometry(self, value: bytes) -> None:
        self._store.setValue("geometry", value)
