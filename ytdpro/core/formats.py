"""Quality presets and their yt-dlp format selectors."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QualityPreset:
    """A user-facing quality choice and the yt-dlp options it implies."""

    label: str
    selector: str
    container: str = "mp4"
    audio_only: bool = False
    audio_codec: str = ""
    fallback_selector: str = ""

    @property
    def needs_ffmpeg(self) -> bool:
        """Merging separate video+audio streams or transcoding audio needs ffmpeg."""
        return self.audio_only or "+" in self.selector

    def selector_for(self, has_ffmpeg: bool) -> str:
        """The format string to actually use.

        Without ffmpeg yt-dlp refuses a ``video+audio`` selector outright rather
        than falling through to the alternative after the slash, so swap in a
        progressive-only selector instead of letting the download abort.
        """
        if has_ffmpeg or not self.needs_ffmpeg or not self.fallback_selector:
            return self.selector
        return self.fallback_selector


# Up to 1080p YouTube still offers H.264/AAC, which plays in every player and
# on every phone. Above that it only serves VP9/AV1, so asking for avc1 there
# would silently cap the download at 1080p -- those tiers take whatever is best.
_COMPATIBLE_TIER_MAX = 1080


def _video(label: str, height: int) -> QualityPreset:
    generic = f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
    if height <= _COMPATIBLE_TIER_MAX:
        selector = (
            f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/{generic}"
        )
    else:
        selector = generic
    return QualityPreset(
        label=label,
        selector=selector,
        fallback_selector=f"best[height<={height}]/best",
    )


VIDEO_PRESETS: tuple[QualityPreset, ...] = (
    QualityPreset("Best available", "bestvideo+bestaudio/best", fallback_selector="best"),
    QualityPreset(
        "Best compatible (H.264)",
        "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo+bestaudio/best",
        fallback_selector="best",
    ),
    _video("2160p (4K)", 2160),
    _video("1440p (2K)", 1440),
    _video("1080p (Full HD)", 1080),
    _video("720p (HD)", 720),
    _video("480p", 480),
    _video("360p", 360),
    _video("240p", 240),
    _video("144p", 144),
    QualityPreset("Smallest file", "worstvideo+worstaudio/worst", fallback_selector="worst"),
)

AUDIO_PRESETS: tuple[QualityPreset, ...] = (
    QualityPreset("Audio only (MP3)", "bestaudio/best", "mp3", True, "mp3", "bestaudio/best"),
    QualityPreset(
        "Audio only (M4A)", "bestaudio[ext=m4a]/bestaudio/best", "m4a", True, "m4a",
        "bestaudio[ext=m4a]/bestaudio/best",
    ),
)

ALL_PRESETS: tuple[QualityPreset, ...] = VIDEO_PRESETS + AUDIO_PRESETS

DEFAULT_PRESET_LABEL = "1080p (Full HD)"


def preset_by_label(label: str) -> QualityPreset:
    """Look up a preset by its display label, falling back to 'Best available'."""
    for preset in ALL_PRESETS:
        if preset.label == label:
            return preset
    return VIDEO_PRESETS[0]


# ----------------------------------------------------------------------------
# Presentation: what the quality picker shows next to each preset.
# ----------------------------------------------------------------------------

_HEIGHT_BADGES = ((2160, "4K"), (1440, "2K"), (1080, "FHD"), (720, "HD"))


def preset_height(preset: QualityPreset) -> int:
    """The height cap a fixed-resolution preset asks for, or 0 if it has none."""
    head = preset.label.split("p", 1)[0]
    return int(head) if head.isdigit() else 0


def preset_group(preset: QualityPreset) -> str:
    """Which section of the picker the preset belongs to."""
    if preset.audio_only:
        return "Audio only"
    if preset_height(preset):
        return "Fixed resolution"
    return "Automatic"


def preset_badge(preset: QualityPreset) -> str:
    """A short tag such as 4K, HD or MP3."""
    if preset.audio_only:
        return preset.audio_codec.upper()
    height = preset_height(preset)
    for minimum, badge in _HEIGHT_BADGES:
        if height >= minimum:
            return badge
    if height:
        return "SD"
    return {"Best available": "MAX", "Best compatible (H.264)": "H.264"}.get(preset.label, "MIN")


def preset_hint(preset: QualityPreset) -> str:
    """One line describing what the preset gives you, before any video is loaded."""
    height = preset_height(preset)
    if preset.audio_only:
        return {
            "mp3": "Plays everywhere · 192 kbps",
            "m4a": "AAC, no re-encoding · smaller and faster",
        }.get(preset.audio_codec, "Audio track only")
    if height > _COMPATIBLE_TIER_MAX:
        return f"Up to {height}p · VP9 or AV1"
    if height:
        return f"Up to {height}p · H.264, plays everywhere"
    return {
        "Best available": "Highest resolution and bitrate offered",
        "Best compatible (H.264)": "Best quality that plays on any device",
        "Smallest file": "Lowest quality · saves space and data",
    }.get(preset.label, "")


# ----------------------------------------------------------------------------
# Per-video estimates, from the format list yt-dlp returns with the metadata.
# ----------------------------------------------------------------------------


def _size(fmt: dict, duration: float) -> int:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return int(size)
    tbr = fmt.get("tbr") or 0
    return int(tbr * 125 * duration) if tbr and duration else 0  # kbit/s -> bytes


def _has_video(fmt: dict) -> bool:
    return fmt.get("vcodec") not in (None, "none") and bool(fmt.get("height"))


def _audio_only(fmt: dict) -> bool:
    return fmt.get("vcodec") == "none" and fmt.get("acodec") not in (None, "none")


def _rank(fmt: dict) -> tuple:
    return (fmt.get("height") or 0, fmt.get("tbr") or fmt.get("abr") or 0)


def max_height(info: dict) -> int:
    """The tallest video stream on offer, or 0 if the list has none."""
    return max((f.get("height") or 0 for f in info.get("formats") or [] if _has_video(f)),
               default=0)


@dataclass(frozen=True)
class PresetEstimate:
    """What a preset would actually fetch for one specific video."""

    height: int = 0  # 0 for audio or when unknown
    size_bytes: int = 0  # 0 when the site does not say
    capped: bool = False  # the video does not go as high as the preset asks


def estimate(info: dict, preset: QualityPreset) -> PresetEstimate:
    """Approximate the resolution and size a preset yields for this video.

    This mirrors the preset selectors closely enough for a hint in the picker;
    yt-dlp makes the real choice when the download starts.
    """
    formats = info.get("formats") or []
    duration = float(info.get("duration") or 0)
    videos = [f for f in formats if _has_video(f)]
    audios = [f for f in formats if _audio_only(f)]

    def best_audio(prefer_mp4a: bool, worst: bool = False) -> dict | None:
        pool = audios
        if prefer_mp4a:
            pool = [a for a in audios if str(a.get("acodec", "")).startswith("mp4a")] or audios
        if not pool:
            return None
        return (min if worst else max)(pool, key=_rank)

    if preset.audio_only:
        audio = best_audio(preset.audio_codec == "m4a")
        if audio is None:
            return PresetEstimate()
        if preset.audio_codec == "mp3" and duration:
            return PresetEstimate(size_bytes=int(192 * 125 * duration))
        return PresetEstimate(size_bytes=_size(audio, duration))

    if not videos:
        return PresetEstimate()

    height = preset_height(preset)
    worst = preset.label == "Smallest file"
    compatible = preset.label == "Best compatible (H.264)" or 0 < height <= _COMPATIBLE_TIER_MAX
    pool = [v for v in videos if not height or (v.get("height") or 0) <= height]
    if not pool:
        pool = [min(videos, key=_rank)]
    if compatible:
        pool = [v for v in pool if str(v.get("vcodec", "")).startswith("avc1")] or pool
    video = (min if worst else max)(pool, key=_rank)
    audio = None
    if video.get("acodec") in (None, "none"):
        audio = best_audio(compatible, worst)
    size_v, size_a = _size(video, duration), _size(audio, duration) if audio else 0
    total = size_v + size_a if size_v and (size_a or audio is None) else 0
    got = int(video.get("height") or 0)
    return PresetEstimate(height=got, size_bytes=total, capped=bool(height) and got < height)
