"""Thin, GUI-agnostic wrapper around yt-dlp.

Nothing in here imports Qt: the engine is callable from a plain script or a test,
and every long-running call takes a ``threading.Event`` so a caller can abort it.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yt_dlp

from .bandwidth import GOVERNOR
from .formats import QualityPreset
from .tasks import DownloadTask, Progress, TaskStatus

log = logging.getLogger(__name__)

ProgressCallback = Callable[[Progress], None]
LogCallback = Callable[[str], None]


class DownloadCancelled(Exception):
    """Raised inside the progress hook to unwind a download the user stopped."""


class MetadataError(Exception):
    """Raised when a URL cannot be resolved into video or playlist metadata."""


FFMPEG_HINT = (
    "This video is only published as separate video and audio streams, which "
    "have to be merged with ffmpeg — and ffmpeg was not found. Install ffmpeg "
    "(or drop the binary into the app's bin/ folder) and try again."
)


BOT_CHECK_HINT = (
    "YouTube is asking this network to sign in before it serves videos (its "
    "\"confirm you're not a bot\" check). Turn on Sign-in cookies in Settings, "
    "using a browser where you are signed in to YouTube, then try again. Waiting "
    "a while or switching connection can also help."
)

BOT_CHECK_WITH_COOKIES_HINT = (
    "YouTube still asked to confirm you're not a bot, even with your sign-in "
    "cookies. Open YouTube in {source} and check you are signed in (play any "
    "video there once), then try again."
)

# Browsers yt-dlp can read cookies from, as (yt-dlp key, display name).
COOKIE_BROWSERS = (
    ("firefox", "Firefox"),
    ("chrome", "Chrome"),
    ("chromium", "Chromium"),
    ("brave", "Brave"),
    ("edge", "Edge"),
    ("opera", "Opera"),
    ("vivaldi", "Vivaldi"),
    ("whale", "Whale"),
    ("safari", "Safari"),
)


@dataclass(frozen=True)
class CookieSource:
    """Where yt-dlp gets YouTube sign-in cookies from; empty means none."""

    browser: str = ""
    file: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.browser or self.file)

    def describe(self) -> str:
        if self.browser:
            return dict(COOKIE_BROWSERS).get(self.browser, self.browser)
        if self.file:
            return Path(self.file).name
        return ""

    def options(self) -> dict:
        if self.browser:
            return {"cookiesfrombrowser": (self.browser,)}
        if self.file and Path(self.file).is_file():
            return {"cookiefile": self.file}
        return {}


_cookies = CookieSource()
_COOKIE_KEYS = frozenset({"cookiesfrombrowser", "cookiefile"})
_COOKIE_ERROR = re.compile(r"cookie|secretstorage|keyring|kwallet|decrypt", re.IGNORECASE)
# Why the chosen cookies last failed to load, so a bot-check error can say so.
_cookie_failure = ""


def set_cookie_source(source: CookieSource) -> None:
    """Applies to every metadata fetch and download started afterwards."""
    global _cookies, _cookie_failure
    _cookies = source
    _cookie_failure = ""


def is_cookie_error(message: str) -> bool:
    return bool(_COOKIE_ERROR.search(message))


def _clean(message: str) -> str:
    """yt-dlp re-wraps its errors, leaving 'ERROR: ERROR: ...'; keep the text once."""
    return re.sub(r"^(?:\s*ERROR:\s*)+", "", message.strip())


def cookie_problem(message: str) -> str:
    """A plain explanation of why the chosen browser's cookies could not be read."""
    name = _cookies.describe() or "browser"
    lowered = message.lower()
    if "secretstorage" in lowered or "keyring" in lowered or "kwallet" in lowered:
        return (f"{name} encrypts its cookies with a key kept in your system keyring, and it "
                "could not be unlocked. Use Firefox, or export a cookies.txt file, in Settings.")
    if "could not find" in lowered or "no such file" in lowered:
        return (f"{name}'s cookie store was not found. Open {name} once and sign in to "
                "YouTube, or pick another browser in Settings.")
    if "locked" in lowered or "permission" in lowered:
        return f"{name}'s cookie store is locked. Close {name} and try again."
    return f"{name}'s cookies could not be read ({_clean(message)})."


def cookie_source() -> CookieSource:
    return _cookies


FORBIDDEN_HINT = (
    "YouTube refused the video stream (HTTP 403 Forbidden), even after retrying with "
    "fresh links. This is usually temporary: try again in a few minutes."
)

JS_RUNTIME_HINT = (
    "No JavaScript runtime was found, so YouTube's player challenges cannot be solved: "
    "some qualities may be missing and downloads are more likely to fail with HTTP 403. "
    "Install Deno (https://deno.com) or Node.js and restart the app."
)

# How many times a download refused with HTTP 403 is retried from a fresh
# extraction (new signed stream URLs), and the pause before each retry.
FORBIDDEN_RETRIES = 2
FORBIDDEN_BACKOFF_S = 2.0


def is_forbidden(message: str) -> bool:
    return bool(re.search(r"HTTP Error 403|403:? Forbidden", message, re.IGNORECASE))


def explain_error(message: str, *, has_ffmpeg: bool) -> str:
    """Replace yt-dlp's opaque errors with the real cause when we know it."""
    if not has_ffmpeg and "Requested format is not available" in message:
        return FFMPEG_HINT
    lowered = message.lower()
    if "confirm you" in lowered and "not a bot" in lowered:
        if _cookies.enabled and _cookie_failure:
            return ("YouTube asked to confirm you're not a bot, and your sign-in cookies "
                    f"could not be used: {_cookie_failure}")
        if _cookies.enabled:
            return BOT_CHECK_WITH_COOKIES_HINT.format(source=_cookies.describe())
        return BOT_CHECK_HINT
    if _cookies.enabled and is_cookie_error(message):
        return f"Could not read your sign-in cookies. {cookie_problem(message)}"
    if is_forbidden(message):
        return FORBIDDEN_HINT if find_js_runtimes() else f"{FORBIDDEN_HINT} {JS_RUNTIME_HINT}"
    return _clean(message)


def _candidate_roots() -> list[Path]:
    """Every directory that might hold a bundled ffmpeg, most specific first.

    A PyInstaller onedir build unpacks data into ``sys._MEIPASS`` (the
    ``_internal`` folder), which is *not* the directory holding the executable —
    so both have to be checked, or the ffmpeg we deliberately bundled is missed.
    A macOS .app puts the executable in ``Contents/MacOS`` and resources in
    ``Contents/Resources``, so that pairing is covered too.
    """
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent
        roots.append(exe_dir)
        # .../Foo.app/Contents/MacOS/foo -> .../Foo.app/Contents/Resources
        if exe_dir.name == "MacOS":
            roots.append(exe_dir.parent / "Resources")
    else:
        roots.append(Path(__file__).resolve().parents[2])
    return roots


def find_ffmpeg() -> str | None:
    """Locate ffmpeg: a bundled or side-by-side copy wins, else fall back to PATH."""
    suffix = ".exe" if sys.platform == "win32" else ""
    for root in _candidate_roots():
        for candidate in (root / "bin" / f"ffmpeg{suffix}", root / f"ffmpeg{suffix}"):
            if candidate.is_file():
                return str(candidate.parent)
    system = shutil.which("ffmpeg")
    if system:
        return str(Path(system).parent)
    return None


# yt-dlp's runtime keys, most preferred first, and the executables for each.
# Deno is first: it is yt-dlp's default and runs the solver sandboxed.
_JS_RUNTIMES = (
    ("deno", ("deno",)),
    ("node", ("node", "nodejs")),
    ("bun", ("bun",)),
    ("quickjs", ("qjs", "quickjs")),
)


def _version_key(path: Path) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", path.name))


def _js_search_dirs() -> list[Path]:
    """Places a runtime is often installed that a desktop launcher's PATH misses.

    An app started from a menu or dock does not read ~/.bashrc or ~/.zshrc, so
    per-user installs (nvm, deno's and bun's installers, Homebrew) are invisible
    to ``shutil.which`` there even though they work in a terminal.
    """
    home = Path.home()
    dirs: list[Path] = []
    for root in _candidate_roots():
        dirs += [root / "bin", root]
    dirs += [home / ".deno" / "bin", home / ".bun" / "bin", home / ".volta" / "bin",
             home / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    nvm = Path(os.environ.get("NVM_DIR") or home / ".nvm") / "versions" / "node"
    if nvm.is_dir():
        dirs += [v / "bin" for v in sorted(nvm.iterdir(), key=_version_key, reverse=True)]
    if sys.platform == "win32":
        for var in ("ProgramFiles", "LOCALAPPDATA", "APPDATA"):
            base = os.environ.get(var)
            if base:
                dirs += [Path(base) / "nodejs", Path(base) / "deno"]
    return dirs


@functools.lru_cache(maxsize=1)
def find_js_runtimes() -> dict[str, dict]:
    """Every JavaScript runtime yt-dlp can use, as its ``js_runtimes`` option.

    yt-dlp only looks for Deno by default; enabling every runtime we can find
    lets it solve YouTube's player challenges with Node, Bun or QuickJS too.
    """
    suffix = ".exe" if sys.platform == "win32" else ""
    search = _js_search_dirs()
    found: dict[str, dict] = {}
    for key, names in _JS_RUNTIMES:
        for name in names:
            path = shutil.which(name)
            if not path:
                for folder in search:
                    candidate = folder / f"{name}{suffix}"
                    if candidate.is_file() and os.access(candidate, os.X_OK):
                        path = str(candidate)
                        break
            if path:
                found[key] = {"path": path}
                break
    return found


def describe_js_runtime() -> str:
    """'node (/path/to/node)' for the runtime yt-dlp will try first, or ''."""
    runtimes = find_js_runtimes()
    if not runtimes:
        return ""
    key, config = next(iter(runtimes.items()))
    return f"{key} ({config['path']})"


_js_hint_shown = threading.Event()


class _YdlLogger:
    """Adapts yt-dlp's logger interface onto an optional callback."""

    def __init__(self, callback: LogCallback | None) -> None:
        self._callback = callback

    def _emit(self, msg: str) -> None:
        log.debug(msg)
        if self._callback:
            self._callback(msg)

    def debug(self, msg: str) -> None:
        # yt-dlp routes its normal stdout chatter through debug() prefixed with
        # "[debug] "; only the unprefixed lines are worth showing a user.
        if not msg.startswith("[debug] "):
            self._emit(msg)

    def info(self, msg: str) -> None:
        self._emit(msg)

    def warning(self, msg: str) -> None:
        if "No supported JavaScript runtime" in msg:
            # yt-dlp repeats this on every request; say it once, in plain words.
            if not _js_hint_shown.is_set():
                _js_hint_shown.set()
                self._emit(f"Warning: {JS_RUNTIME_HINT}")
            return
        self._emit(f"Warning: {msg}")

    def error(self, msg: str) -> None:
        self._emit(f"Error: {msg}")


@dataclass(frozen=True)
class DownloadExtras:
    """Optional, user-controlled additions to every download.

    Metadata and subtitle embedding are ffmpeg post-processing steps, so they
    quietly do nothing without ffmpeg. (The speed limit is not here: it is one
    total shared by every download, see :mod:`ytdpro.core.bandwidth`.)
    """

    embed_metadata: bool = False
    embed_subtitles: bool = False
    subtitle_langs: tuple[str, ...] = ("en", "en-US", "en-GB")


def apply_extras(
    options: dict, extras: DownloadExtras, *, audio_only: bool, has_ffmpeg: bool
) -> dict:
    """Merge :class:`DownloadExtras` into a yt-dlp option dict (returns the same dict)."""
    postprocessors = list(options.get("postprocessors") or [])
    if has_ffmpeg and extras.embed_subtitles and not audio_only:
        options["writesubtitles"] = True
        options["subtitleslangs"] = list(extras.subtitle_langs)
        postprocessors.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})
    if has_ffmpeg and extras.embed_metadata:
        postprocessors.append(
            {"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": not audio_only}
        )
    if postprocessors:
        options["postprocessors"] = postprocessors
    return options


def _base_options(log_callback: LogCallback | None) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "ignoreerrors": False,
        "logger": _YdlLogger(log_callback),
    }
    options |= _cookies.options()
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        # Also for metadata-only calls, which otherwise warn "ffmpeg not found".
        options["ffmpeg_location"] = ffmpeg
    runtimes = find_js_runtimes()
    if runtimes:
        # A fresh dict per call: yt-dlp normalises the one it is given in place.
        options["js_runtimes"] = {k: dict(v) for k, v in runtimes.items()}
    return options


def _extract(options: dict, url: str, *, download: bool,
             log_callback: LogCallback | None = None) -> tuple[dict | None, str]:
    """Run one yt-dlp extraction; returns (info, final file path when downloading).

    If the chosen sign-in cookies cannot be loaded (a locked or encrypted
    browser store, say), carry on without them rather than failing a request
    that might not need them, and say why once.
    """
    global _cookie_failure
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=download)
            path = ""
            if download and info:
                requested = info.get("requested_downloads") or []
                if requested:
                    path = requested[0].get("filepath", "")
                if not path:
                    path = ydl.prepare_filename(info)
            return info, path
    except DownloadCancelled:
        raise
    except Exception as exc:
        if not (_COOKIE_KEYS & options.keys()) or not is_cookie_error(str(exc)):
            raise
        problem = cookie_problem(str(exc))
        if problem != _cookie_failure:
            _cookie_failure = problem
            if log_callback:
                log_callback(f"Warning: Continuing without sign-in cookies. {problem}")
        trimmed = {k: v for k, v in options.items() if k not in _COOKIE_KEYS}
        return _extract(trimmed, url, download=download, log_callback=log_callback)


def fetch_video_info(url: str, log_callback: LogCallback | None = None) -> dict:
    """Resolve a single video URL to its metadata dict."""
    options = _base_options(log_callback) | {"skip_download": True}
    try:
        info, _ = _extract(options, url, download=False, log_callback=log_callback)
    except Exception as exc:  # yt-dlp raises a wide range of error types
        raise MetadataError(explain_error(str(exc), has_ffmpeg=True)) from exc
    if not info:
        raise MetadataError("No video information returned for this URL.")
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise MetadataError("This playlist is empty.")
        return entries[0]
    return info


def fetch_playlist(
    url: str, log_callback: LogCallback | None = None
) -> tuple[str, list[DownloadTask]]:
    """Resolve a playlist URL to its title and one task per entry.

    Uses a flat extraction so a 200-video playlist resolves in one request
    instead of one request per video.
    """
    options = _base_options(log_callback) | {
        "extract_flat": "in_playlist",
        "skip_download": True,
        "noplaylist": False,
    }
    try:
        info, _ = _extract(options, url, download=False, log_callback=log_callback)
    except Exception as exc:
        raise MetadataError(explain_error(str(exc), has_ffmpeg=True)) from exc

    if not info:
        raise MetadataError("Nothing could be read from this URL.")
    if info.get("_type") != "playlist":
        # A single video URL: treat it as a one-item playlist rather than erroring.
        return info.get("title", "Video"), [
            DownloadTask(
                url=info.get("webpage_url") or url,
                title=info.get("title", ""),
                duration=int(info.get("duration") or 0),
                uploader=info.get("uploader", ""),
                index=1,
            )
        ]

    tasks: list[DownloadTask] = []
    for position, entry in enumerate(info.get("entries") or [], start=1):
        if not entry:
            continue  # private / deleted videos come through as None
        entry_url = entry.get("url") or entry.get("webpage_url")
        if not entry_url:
            continue
        if not entry_url.startswith("http"):
            entry_url = f"https://www.youtube.com/watch?v={entry_url}"
        tasks.append(
            DownloadTask(
                url=entry_url,
                title=entry.get("title") or f"Video {position}",
                duration=int(entry.get("duration") or 0),
                uploader=entry.get("uploader") or entry.get("channel") or "",
                index=position,
            )
        )

    if not tasks:
        raise MetadataError("This playlist has no downloadable videos.")
    return info.get("title") or "Playlist", tasks


def _build_progress(data: dict) -> Progress:
    """Normalise one yt-dlp progress dict into a Progress snapshot."""
    total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
    downloaded = int(data.get("downloaded_bytes") or 0)
    percent = (downloaded / total * 100.0) if total else 0.0
    info = data.get("info_dict") or {}
    return Progress(
        status=TaskStatus.DOWNLOADING,
        percent=min(percent, 100.0),
        downloaded_bytes=downloaded,
        total_bytes=total,
        speed=float(data.get("speed") or 0.0),
        eta=int(data.get("eta") or 0),
        format_note=info.get("format_note") or info.get("resolution") or "",
        filename=data.get("filename", ""),
        title=info.get("title") or "",
    )


def build_download_options(
    preset: QualityPreset,
    destination: Path,
    *,
    ffmpeg_location: str | None = None,
    concurrent_fragments: int = 4,
    output_template: str = "%(title)s.%(ext)s",
    log_callback: LogCallback | None = None,
    extras: DownloadExtras | None = None,
) -> dict:
    """Assemble the yt-dlp option dict for one download."""
    has_ffmpeg = bool(ffmpeg_location)
    if preset.needs_ffmpeg and not has_ffmpeg and log_callback:
        log_callback(
            f"ffmpeg is not available — falling back to a single-stream format "
            f"for '{preset.label}'. Install ffmpeg for the full quality range."
        )

    options = _base_options(log_callback) | {
        "format": preset.selector_for(has_ffmpeg),
        "outtmpl": str(destination / output_template),
        "concurrent_fragment_downloads": max(1, concurrent_fragments),
        "retries": 5,
        "fragment_retries": 5,
        "restrictfilenames": False,
        "windowsfilenames": sys.platform == "win32",
        "overwrites": False,
        "continuedl": True,
    }

    if preset.audio_only:
        # Converting to mp3/m4a is an ffmpeg job; without it, keep the source audio.
        if has_ffmpeg:
            options["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": preset.audio_codec or "mp3",
                    "preferredquality": "192",
                }
            ]
    elif has_ffmpeg:
        options["merge_output_format"] = preset.container

    if ffmpeg_location:
        options["ffmpeg_location"] = ffmpeg_location
    if extras is not None:
        apply_extras(options, extras, audio_only=preset.audio_only, has_ffmpeg=has_ffmpeg)
    return options


PAUSE_POLL_S = 0.2


def wait_while_paused(
    pause_event: threading.Event | None,
    cancel_event: threading.Event | None,
    *,
    on_paused: Callable[[], None] | None = None,
) -> bool:
    """Block the calling (download) thread while ``pause_event`` is set.

    yt-dlp calls its progress hook from the thread doing the transfer, so
    holding the hook holds the transfer: nothing is read from the socket and the
    partial ``.part`` file stays where it is. If the server drops the idle
    connection meanwhile, yt-dlp's own retry resumes from the bytes on disk.
    Cancelling still works while paused. Returns True if it actually paused.
    """
    if pause_event is None or not pause_event.is_set():
        return False
    if on_paused is not None:
        on_paused()
    while pause_event.is_set():
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled
        time.sleep(PAUSE_POLL_S)
    return True


def download(
    task: DownloadTask,
    destination: Path,
    preset: QualityPreset,
    *,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
    log_callback: LogCallback | None = None,
    concurrent_fragments: int = 4,
    output_template: str = "%(title)s.%(ext)s",
    extras: DownloadExtras | None = None,
    throttle: Callable[[int, Callable[[], bool]], float] | None = None,
) -> str:
    """Download one video. Returns the final file path.

    ``throttle(downloaded_bytes, should_stop)`` is called for every block and
    may sleep to hold the download to its share of the bandwidth. By default
    this process's own :data:`~ytdpro.core.bandwidth.GOVERNOR` decides; a child
    process passes the cap its parent hands it instead.

    Raises :class:`DownloadCancelled` if ``cancel_event`` is set part-way through.
    While ``pause_event`` is set the download holds still (see :func:`wait_while_paused`).
    """
    destination.mkdir(parents=True, exist_ok=True)
    final_path = ""
    last: list[Progress] = [Progress(status=TaskStatus.DOWNLOADING)]

    def check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled

    def stopping() -> bool:
        return bool((cancel_event is not None and cancel_event.is_set())
                    or (pause_event is not None and pause_event.is_set()))

    def progress_hook(data: dict) -> None:
        check_cancelled()
        status = data.get("status")
        if status == "downloading":
            wait_while_paused(pause_event, cancel_event, on_paused=_announce_pause)
            # Hold this download to its fair share of the bandwidth. yt-dlp
            # calls the hook on the thread doing the transfer, so sleeping here
            # slows exactly that transfer (each fragment thread of an HLS one).
            limit(int(data.get("downloaded_bytes") or 0), stopping)
            check_cancelled()
        if status == "downloading" and on_progress:
            last[0] = _build_progress(data)
            on_progress(last[0])
        elif status == "finished" and on_progress:
            # The stream is on disk; ffmpeg merge/extract may still follow.
            on_progress(
                Progress(
                    status=TaskStatus.MERGING,
                    percent=100.0,
                    downloaded_bytes=int(data.get("downloaded_bytes") or 0),
                    total_bytes=int(data.get("total_bytes") or 0),
                    filename=data.get("filename", ""),
                )
            )

    def _announce_pause() -> None:
        if on_progress:
            prev = last[0]
            on_progress(
                Progress(
                    status=TaskStatus.PAUSED,
                    percent=prev.percent,
                    downloaded_bytes=prev.downloaded_bytes,
                    total_bytes=prev.total_bytes,
                    format_note=prev.format_note,
                    filename=prev.filename,
                )
            )

    def postprocessor_hook(data: dict) -> None:
        check_cancelled()
        if data.get("status") == "started" and on_progress:
            on_progress(Progress(status=TaskStatus.MERGING, percent=100.0))

    options = build_download_options(
        preset,
        destination,
        ffmpeg_location=find_ffmpeg(),
        concurrent_fragments=concurrent_fragments,
        output_template=output_template,
        log_callback=log_callback,
        extras=extras,
    )
    options["progress_hooks"] = [progress_hook]
    options["postprocessor_hooks"] = [postprocessor_hook]

    check_cancelled()
    flow = GOVERNOR.open() if throttle is None else None
    limit = flow.report if flow is not None else throttle
    try:
        return _download_attempts(task, options, final_path, cancel_event, on_progress,
                                  log_callback)
    finally:
        if flow is not None:
            GOVERNOR.close(flow)


def _download_attempts(
    task: DownloadTask,
    options: dict,
    final_path: str,
    cancel_event: threading.Event | None,
    on_progress: ProgressCallback | None,
    log_callback: LogCallback | None,
) -> str:
    """Run the download, retrying with fresh links when YouTube answers 403."""
    attempts = 1 + FORBIDDEN_RETRIES
    for attempt in range(1, attempts + 1):
        try:
            _info, final_path = _extract(options, task.url, download=True,
                                         log_callback=log_callback)
            break
        except DownloadCancelled:
            raise
        except Exception as exc:
            # yt-dlp wraps a cancelled hook in its own DownloadError, so re-check.
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled from exc
            if is_forbidden(str(exc)) and attempt < attempts:
                # YouTube's signed stream URLs are sometimes refused outright; a
                # fresh extraction hands out new ones and usually goes through.
                if log_callback:
                    log_callback(
                        f"YouTube refused the stream (HTTP 403). Retrying with fresh "
                        f"links ({attempt}/{FORBIDDEN_RETRIES})…"
                    )
                if on_progress:
                    on_progress(Progress(status=TaskStatus.FETCHING))
                _sleep_unless_cancelled(FORBIDDEN_BACKOFF_S * attempt, cancel_event)
                continue
            raise RuntimeError(
                explain_error(str(exc), has_ffmpeg=bool(find_ffmpeg()))
            ) from exc

    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled
    return final_path


def _sleep_unless_cancelled(seconds: float, cancel_event: threading.Event | None) -> None:
    if cancel_event is None:
        time.sleep(seconds)
    elif cancel_event.wait(seconds):
        raise DownloadCancelled
