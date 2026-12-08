"""YouTube Downloader Pro for Android: paste or share a link, pick a quality, save."""

from __future__ import annotations

import contextlib
import os
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

import toga
from toga.style import Pack

from . import android_bridge as bridge
from . import downloader as dl

ACCENT = "#3d6bff"
ACCENT_TEXT = "#ffffff"
MUTED = "#8a93a3"
UI_INTERVAL_S = 0.15
# Android labels do not wrap on their own; break text to fit a narrow phone.
WRAP = 34


def wrap(text: str) -> str:
    return "\n".join(textwrap.fill(line, WRAP) for line in text.splitlines() or [""])


def _use_bundled_certificates() -> None:
    """Point Python's TLS at certifi's CA list; Android keeps its own elsewhere."""
    try:
        import certifi

        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    except ImportError:
        pass


class YouTubeDownloaderPro(toga.App):
    def startup(self) -> None:
        _use_bundled_certificates()
        self.info: dict | None = None
        self.controls: dl.Controls | None = None
        self.saved_path: Path | None = None
        self.labels: dict[str, dl.Quality] = {}
        self._last_ui = 0.0

        self.main_window = toga.MainWindow(title=self.formal_name)
        self.main_window.content = toga.ScrollContainer(
            content=self._build(), horizontal=False, style=Pack(flex=1)
        )
        self.main_window.on_gain_focus = self._check_shared_link
        self.main_window.show()

    def on_running(self) -> None:
        if "--self-test" in sys.argv and not getattr(YouTubeDownloaderPro, "_tested", False):
            YouTubeDownloaderPro._tested = True  # once per process
            threading.Thread(target=self_test, args=(self,), daemon=True).start()
        # Opened from the share sheet: the link is waiting in the launch intent.
        self._check_shared_link()

    # ------------------------------------------------------------- layout --
    def _build(self) -> toga.Box:
        hint = toga.Label(wrap("Paste a link, or share one here from the YouTube app."),
                          style=Pack(color=MUTED))

        self.url_input = toga.TextInput(placeholder="https://youtube.com/watch?v=…",
                                        on_confirm=self.fetch, style=Pack(flex=1))
        self.fetch_button = toga.Button("Fetch", on_press=self.fetch,
                                        style=Pack(margin_left=8))
        url_row = toga.Box(children=[self.url_input, self.fetch_button],
                           style=Pack(direction="row", align_items="center", margin_top=16))

        self.thumbnail = toga.ImageView(style=Pack(height=190, margin_top=16))
        self.title_label = toga.Label("", style=Pack(font_size=16, font_weight="bold",
                                                     margin_top=10))
        self.meta_label = toga.Label("", style=Pack(color=MUTED, margin_top=2))
        self.preview = toga.Box(children=[self.thumbnail, self.title_label, self.meta_label],
                                style=Pack(direction="column", display="none"))

        self.quality = toga.Selection(items=[q.label for q in dl.QUALITIES],
                                      style=Pack(margin_top=6))
        self.quality.value = dl.quality_by_label("").label
        quality_box = toga.Box(
            children=[toga.Label("Quality", style=Pack(color=MUTED)), self.quality],
            style=Pack(direction="column", margin_top=16),
        )

        self.download_button = toga.Button(
            "Download", on_press=self.start_download, enabled=False,
            style=Pack(margin_top=16, height=52, font_weight="bold",
                       background_color=ACCENT, color=ACCENT_TEXT),
        )
        self.pause_button = toga.Button("Pause", on_press=self.toggle_pause, enabled=False,
                                        style=Pack(flex=1, margin_right=4))
        self.cancel_button = toga.Button("Cancel", on_press=self.cancel, enabled=False,
                                         style=Pack(flex=1, margin_left=4))
        controls_row = toga.Box(children=[self.pause_button, self.cancel_button],
                                style=Pack(direction="row", margin_top=8))

        self.progress = toga.ProgressBar(max=1.0, style=Pack(margin_top=18))
        self.status_label = toga.Label("Ready", style=Pack(margin_top=8))
        self.speed_label = toga.Label("", style=Pack(color=MUTED, margin_top=2))
        self.open_button = toga.Button("Open", on_press=self.open_saved,
                                       style=Pack(margin_top=10, display="none"))

        self.folder = bridge.downloads_dir()
        where = toga.Label(f"Saved to\n{bridge.friendly_path(self.folder)}",
                           style=Pack(color=MUTED, margin_top=18, font_size=12))
        note = toga.Label("Videos are MP4 (H.264), up to 1080p.",
                          style=Pack(color=MUTED, margin_top=6, font_size=12))

        return toga.Box(
            children=[hint, url_row, self.preview, quality_box,
                      self.download_button, controls_row, self.progress,
                      self.status_label, self.speed_label, self.open_button, where, note],
            style=Pack(direction="column", margin=20),
        )

    # -------------------------------------------------------------- helpers --
    def _ui(self, fn, *args) -> None:
        """Run ``fn`` on the UI thread (call from a worker thread)."""
        self.loop.call_soon_threadsafe(fn, *args)

    def _set_busy(self, busy: bool) -> None:
        self.fetch_button.enabled = not busy
        self.url_input.readonly = busy
        self.quality.enabled = not busy
        self.download_button.enabled = not busy and self.info is not None
        self.pause_button.enabled = busy
        self.cancel_button.enabled = busy
        if not busy:
            self.pause_button.text = "Pause"
        bridge.keep_screen_on(busy)

    def _status(self, text: str, speed: str = "") -> None:
        self.status_label.text = wrap(text)
        self.speed_label.text = speed

    def _check_shared_link(self, *_args) -> None:
        text = bridge.take_shared_text()
        link = next((w for w in text.split() if w.startswith(("http://", "https://"))), "")
        if link and self.controls is None:
            self.url_input.value = link
            self.fetch()

    # ----------------------------------------------------------------- fetch --
    def fetch(self, *_args) -> None:
        url = (self.url_input.value or "").strip()
        if not url.startswith(("http://", "https://")):
            self._status("Paste a link that starts with https://")
            return
        self.fetch_button.enabled = False
        self.download_button.enabled = False
        self.open_button.style.display = "none"
        self.progress.value = 0
        self.progress.start()
        self._status("Looking up the video…")
        threading.Thread(target=self._fetch_worker, args=(url,), daemon=True).start()

    def _fetch_worker(self, url: str) -> None:
        try:
            info = dl.fetch_info(url)
        except Exception as exc:
            self._ui(self._fetch_failed, dl.friendly_error(exc))
            return
        sizes = {q.key: dl.estimate_size(info, q) for q in dl.QUALITIES}
        self._ui(self._fetch_done, info, sizes)
        thumb = info.get("thumbnail")
        if thumb:
            try:
                request = urllib.request.Request(thumb, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(request, timeout=20) as response:
                    data = response.read()
                self._ui(self._show_thumbnail, data)
            except Exception:
                pass

    def _fetch_failed(self, error: str) -> None:
        self.progress.stop()
        self.fetch_button.enabled = True
        self._status(f"Could not read that link: {error}")

    def _fetch_done(self, info: dict, sizes: dict[str, float]) -> None:
        self.progress.stop()
        self.info = info
        self.fetch_button.enabled = True
        self.download_button.enabled = True
        self.title_label.text = wrap(info.get("title") or "Untitled")
        bits = [info.get("uploader") or info.get("channel") or "",
                dl.human_duration(info.get("duration") or 0)]
        self.meta_label.text = "  ·  ".join(b for b in bits if b)
        self.preview.style.display = "pack"

        previous = self.labels.get(self.quality.value) if self.labels else None
        previous = previous or dl.quality_by_label(self.quality.value or "")
        self.labels = {}
        for quality in dl.QUALITIES:
            size = sizes.get(quality.key) or 0
            label = f"{quality.label}  ·  ≈ {dl.human_bytes(size)}" if size else quality.label
            self.labels[label] = quality
        self.quality.items = list(self.labels)
        self.quality.value = next(k for k, v in self.labels.items() if v == previous)
        self._status("Ready to download")

    def _show_thumbnail(self, data: bytes) -> None:
        with contextlib.suppress(Exception):
            self.thumbnail.image = toga.Image(src=data)

    # -------------------------------------------------------------- download --
    def start_download(self, *_args) -> None:
        if self.info is None:
            return
        quality = self.labels.get(self.quality.value) or dl.quality_by_label(self.quality.value)
        self.controls = dl.Controls.new()
        self.saved_path = None
        self.open_button.style.display = "none"
        self.progress.value = 0
        self._set_busy(True)
        self._status("Starting…")
        threading.Thread(target=self._download_worker, args=(self.info, quality, self.controls),
                         daemon=True).start()

    def _download_worker(self, info: dict, quality: dl.Quality, controls: dl.Controls) -> None:
        def report(update: dl.Update) -> None:
            now = time.monotonic()
            if update.fraction >= 0 and now - self._last_ui < UI_INTERVAL_S:
                return
            self._last_ui = now
            self._ui(self._on_update, update)

        work = Path(self.paths.cache) / "downloads"
        merge = bridge.merge if bridge.can_merge() else None
        try:
            path = dl.download(info, quality, self.folder, work, controls, report, merge)
        except dl.Cancelled:
            self._ui(self._finished, None, "Cancelled")
            return
        except Exception as exc:
            self._ui(self._finished, None, f"Failed: {dl.friendly_error(exc)}")
            return
        bridge.add_to_media_library(path)
        self._ui(self._finished, path, "Saved")

    def _on_update(self, update: dl.Update) -> None:
        if update.fraction == -2:  # paused
            self._status(update.status)
            return
        if self.controls is not None and self.controls.pause.is_set():
            return
        if update.fraction >= 0:
            self.progress.value = update.fraction
        self._status(update.status, update.speed)

    def _finished(self, path: Path | None, outcome: str) -> None:
        self.controls = None
        self._set_busy(False)
        if path is not None:
            self.saved_path = path
            self.progress.value = 1.0
            self._status(f"Saved {path.name}")
            self.open_button.style.display = "pack"
        else:
            self._status(outcome)

    def toggle_pause(self, *_args) -> None:
        if self.controls is None:
            return
        if self.controls.pause.is_set():
            self.controls.pause.clear()
            self.pause_button.text = "Pause"
            self._status("Resuming…")
        else:
            self.controls.pause.set()
            self.pause_button.text = "Resume"
            self._status("Pausing…")

    def cancel(self, *_args) -> None:
        if self.controls is not None:
            self.controls.cancel.set()
            self._status("Cancelling…")

    def open_saved(self, *_args) -> None:
        if self.saved_path is None:
            return
        mime = "audio/mp4" if self.saved_path.suffix == ".m4a" else "video/mp4"
        if not bridge.open_file(self.saved_path, mime):
            self._status(f"Saved to {bridge.friendly_path(self.saved_path)}")


def self_test(app: YouTubeDownloaderPro) -> None:
    """Check the device-side pieces no desktop test can; the result goes to logcat.

    Started with ``--self-test`` (CI passes it through Briefcase's
    org.beeware.ARGV launch extra): writes to the shared Download folder, then
    merges the short H.264 and AAC clips shipped in ``selftest/`` with
    MediaMuxer and checks the result has both tracks.
    """
    try:
        folder = bridge.downloads_dir()
        probe = folder / ".selftest"
        probe.write_text("ok")
        probe.unlink()
        print(f"YTDPRO SELFTEST storage {folder}")
        from importlib.resources import as_file, files

        clips = files(__package__) / "selftest"
        out = Path(app.paths.cache) / "selftest-merged.mp4"
        out.unlink(missing_ok=True)
        started = time.monotonic()
        with as_file(clips / "video.mp4") as video, as_file(clips / "audio.m4a") as audio:
            bridge.merge(Path(video), Path(audio), out)
        tracks = sorted(m.split("/")[0] for m in bridge.track_mimes(out))
        if tracks != ["audio", "video"] or out.stat().st_size == 0:
            raise RuntimeError(f"merged file has tracks {tracks}")
        print(f"YTDPRO SELFTEST merge {out.stat().st_size} bytes "
              f"in {time.monotonic() - started:.2f}s")
        print("YTDPRO SELFTEST OK")
    except Exception as exc:  # report, never crash the app
        import traceback

        traceback.print_exc()
        print(f"YTDPRO SELFTEST FAILED: {exc!r}")


def main() -> YouTubeDownloaderPro:
    return YouTubeDownloaderPro(
        formal_name="YouTube Downloader Pro",
        app_id="com.ddipayan00.youtubedownloaderpro",
    )
