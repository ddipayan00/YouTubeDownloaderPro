"""Download logic for the phone app: plain Python on top of yt-dlp.

Phones have no ffmpeg, and YouTube serves anything above the lowest quality as
separate video and audio streams. So a video download is two transfers (an
H.264 MP4 video stream and an AAC M4A audio stream) followed by a merge, which
the caller supplies (on Android, ``MediaMuxer``, see ``platform.py``). H.264 and
AAC are the codecs MediaMuxer can put in an MP4, which caps video at 1080p.

Nothing here imports Android or Toga, so it runs (and is tested) on a desktop.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yt_dlp
from yt_dlp.utils import sanitize_filename


@dataclass(frozen=True)
class Quality:
    key: str
    label: str
    height: int = 0  # 0 = audio only

    @property
    def audio_only(self) -> bool:
        return self.height == 0


QUALITIES: tuple[Quality, ...] = (
    Quality("1080", "1080p · Full HD", 1080),
    Quality("720", "720p · HD", 720),
    Quality("480", "480p", 480),
    Quality("360", "360p · saves data", 360),
    Quality("audio", "Audio only · M4A", 0),
)
DEFAULT_QUALITY = "720"


def quality_by_label(label: str) -> Quality:
    for quality in QUALITIES:
        if quality.label == label:
            return quality
    return next(q for q in QUALITIES if q.key == DEFAULT_QUALITY)


AUDIO_SELECTOR = "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]"


def video_selector(height: int) -> str:
    """An H.264 MP4 video stream no taller than ``height``."""
    return (
        f"bestvideo[height<={height}][vcodec^=avc1][ext=mp4]"
        f"/bestvideo[height<={height}][vcodec^=avc1]"
    )


def single_file_selector(height: int) -> str:
    """A stream that already has sound, for sites that still offer one."""
    return f"best[height<={height}][vcodec!=none][acodec!=none][ext=mp4]"


class Cancelled(Exception):
    """The user stopped the download."""


@dataclass
class Controls:
    """Shared between the UI and the download thread."""

    pause: threading.Event
    cancel: threading.Event

    @classmethod
    def new(cls) -> Controls:
        return cls(threading.Event(), threading.Event())

    def checkpoint(self, on_paused: Callable[[], None] | None = None) -> None:
        """Raise if cancelled; block (re-checking cancel) while paused."""
        if self.cancel.is_set():
            raise Cancelled
        if self.pause.is_set():
            if on_paused:
                on_paused()
            while self.pause.is_set():
                if self.cancel.is_set():
                    raise Cancelled
                time.sleep(0.2)


@dataclass
class Update:
    """A progress report for the UI."""

    fraction: float  # 0..1 over the whole job, or -1 when unknown
    status: str
    speed: str = ""


ProgressFn = Callable[[Update], None]
MergeFn = Callable[[Path, Path, Path], None]


def human_bytes(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def human_duration(seconds: float) -> str:
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _base_options() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "continuedl": True,
        # No ffmpeg on a phone: never let yt-dlp try a post-processing step.
        "fixup": "never",
    }


def fetch_info(url: str) -> dict:
    with yt_dlp.YoutubeDL(_base_options()) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise RuntimeError("That link did not lead to a video.")
    if info.get("_type") == "playlist":
        raise RuntimeError("That is a playlist. Open a single video and share or paste its link.")
    return info


def unique_path(folder: Path, stem: str, ext: str) -> Path:
    """``folder/stem.ext``, or ``stem (2).ext`` and so on if that already exists."""
    candidate = folder / f"{stem}.{ext}"
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({number}).{ext}"
        number += 1
    return candidate


def _pick(info: dict, selector: str) -> dict | None:
    """The format yt-dlp would choose for ``selector``, without downloading."""
    with yt_dlp.YoutubeDL({**_base_options(), "format": selector}) as ydl:
        try:
            chosen = list(ydl.build_format_selector(selector)(
                {"formats": info.get("formats") or [], "has_merged_format": False,
                 "incomplete_formats": False}
            ))
        except Exception:
            return None
    return chosen[0] if chosen else None


def _size(fmt: dict, duration: float) -> float:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return float(size)
    tbr = fmt.get("tbr") or 0
    return float(tbr * 125 * duration) if tbr and duration else 0.0


@dataclass
class Plan:
    """What a download will fetch: one stream, or a video and an audio to merge."""

    streams: list[dict]
    ext: str
    height: int = 0

    @property
    def needs_merge(self) -> bool:
        return len(self.streams) == 2


def plan(info: dict, quality: Quality) -> Plan:
    audio = _pick(info, AUDIO_SELECTOR)
    if quality.audio_only:
        if audio is None:
            raise RuntimeError("This video has no M4A audio track to save.")
        return Plan([audio], "m4a")
    video = _pick(info, video_selector(quality.height))
    if video is not None and audio is not None:
        return Plan([video, audio], "mp4", int(video.get("height") or 0))
    single = _pick(info, single_file_selector(quality.height))
    if single is not None:
        return Plan([single], "mp4", int(single.get("height") or 0))
    raise RuntimeError("No MP4 version of this video is available at that quality.")


def estimate_size(info: dict, quality: Quality) -> float:
    try:
        chosen = plan(info, quality)
    except RuntimeError:
        return 0.0
    duration = float(info.get("duration") or 0)
    return sum(_size(f, duration) for f in chosen.streams)


def download(
    info: dict,
    quality: Quality,
    destination: Path,
    work_dir: Path,
    controls: Controls,
    on_progress: ProgressFn,
    merge: MergeFn | None,
) -> Path:
    """Fetch the planned streams into ``work_dir``, merge, and move to ``destination``.

    Returns the saved file. Raises :class:`Cancelled` if the user stops it.
    """
    chosen = plan(info, quality)
    if chosen.needs_merge and merge is None:
        raise RuntimeError("Merging video and audio is not supported on this device.")
    destination.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    duration = float(info.get("duration") or 0)
    sizes = [_size(f, duration) or 1.0 for f in chosen.streams]
    total = sum(sizes)
    merge_share = 0.04 if chosen.needs_merge else 0.0
    shares = [size / total * (1 - merge_share) for size in sizes]
    progress = [0.0] * len(chosen.streams)
    parts: dict[int, Path] = {}

    # Which planned stream a hook call is about: audio is the one with no video.
    def slot(fmt: dict) -> int:
        if not chosen.needs_merge:
            return 0
        return 1 if fmt.get("vcodec") in (None, "none") else 0

    def what(index: int) -> str:
        return ("video", "audio")[index] if chosen.needs_merge else "file"

    def hook(data: dict) -> None:
        index = slot(data.get("info_dict") or {})
        controls.checkpoint(on_paused=lambda: on_progress(Update(-2, f"Paused · {what(index)}")))
        if data.get("status") == "finished":
            parts[index] = Path(data["filename"])
            progress[index] = 1.0
            return
        if data.get("status") != "downloading":
            return
        got = data.get("downloaded_bytes") or 0
        want = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
        progress[index] = min(1.0, got / want) if want else 0.0
        speed = data.get("speed") or 0
        status = f"Downloading {what(index)}"
        if want:
            status += f" · {human_bytes(got)} of {human_bytes(want)}"
        overall = sum(share * done for share, done in zip(shares, progress, strict=True))
        on_progress(Update(overall, status, f"{human_bytes(speed)}/s" if speed else ""))

    # One YoutubeDL does the extraction and every transfer: stream URLs can be
    # tied to the session that resolved them. "a,b" fetches each as its own
    # file; the plan's exact ids come first, the general selectors are backup.
    if chosen.needs_merge:
        video, audio = chosen.streams
        selector = (f"{video['format_id']}/{video_selector(quality.height)},"
                    f"{audio['format_id']}/{AUDIO_SELECTOR}")
    else:
        selector = chosen.streams[0]["format_id"]
    options = {
        **_base_options(),
        "format": selector,
        "outtmpl": str(work_dir / f"{info.get('id', 'video')}.%(format_id)s.%(ext)s"),
        "progress_hooks": [hook],
    }
    controls.checkpoint()
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.extract_info(info.get("webpage_url") or info["original_url"], download=True)
    except Cancelled:
        raise
    except Exception as exc:
        if controls.cancel.is_set():
            raise Cancelled from exc
        raise RuntimeError(_clean_error(exc)) from exc
    if len(parts) != len(chosen.streams):
        raise RuntimeError("The download finished without all of its parts.")

    controls.checkpoint()
    stem = sanitize_filename(info.get("title") or info.get("id") or "video", restricted=False)
    stem = stem.strip().rstrip(".") or "video"
    target = unique_path(destination, stem[:120], chosen.ext)
    if chosen.needs_merge:
        on_progress(Update(1 - merge_share, "Joining video and audio…"))
        temp = work_dir / f"{info.get('id', 'video')}.merged.mp4"
        temp.unlink(missing_ok=True)
        merge(parts[0], parts[1], temp)
        _move(temp, target)
    else:
        _move(parts[0], target)
    for part in parts.values():
        part.unlink(missing_ok=True)
    on_progress(Update(1.0, "Saved"))
    return target


def _clean_error(exc: Exception) -> str:
    """yt-dlp's message without its 'ERROR: ' prefix."""
    return str(exc).removeprefix("ERROR: ").strip()


BOT_CHECK_HINT = (
    "YouTube wants this network to sign in before it serves videos. "
    "Try again in a while, or switch between Wi-Fi and mobile data."
)


def friendly_error(exc: Exception | str) -> str:
    """A short, plain explanation for the errors people actually hit."""
    text = _clean_error(exc) if isinstance(exc, Exception) else str(exc)
    lowered = text.lower()
    if "confirm you" in lowered and "not a bot" in lowered:
        return BOT_CHECK_HINT
    if "private video" in lowered:
        return "This video is private."
    if "video unavailable" in lowered:
        return "This video is unavailable."
    if "unable to download webpage" in lowered or "getaddrinfo" in lowered:
        return "No connection. Check your internet and try again."
    # yt-dlp prefixes "[youtube] <id>: "; the rest is the useful part.
    if text.startswith("[") and ": " in text:
        text = text.split(": ", 1)[1]
    return text.split(". See ")[0][:200]


def _move(source: Path, target: Path) -> None:
    """Rename when possible; copy across filesystems (app cache -> shared storage)."""
    try:
        source.replace(target)
    except OSError:
        import shutil

        shutil.copyfile(source, target)
        source.unlink(missing_ok=True)
