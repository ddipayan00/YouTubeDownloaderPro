"""Pausing downloads, and the quality picker's per-preset hints and estimates."""

from __future__ import annotations

import threading
import time

import pytest

from ytdpro.core import engine, formats
from ytdpro.core.formats import preset_by_label
from ytdpro.core.tasks import TaskStatus


class TestTaskStatus:
    def test_paused_is_running_but_not_active(self):
        assert TaskStatus.PAUSED.is_running
        assert not TaskStatus.PAUSED.is_active
        assert not TaskStatus.PAUSED.is_terminal
        assert TaskStatus.DOWNLOADING.is_running
        assert not TaskStatus.QUEUED.is_running


class TestWaitWhilePaused:
    def test_returns_immediately_when_not_paused(self):
        assert engine.wait_while_paused(None, None) is False
        assert engine.wait_while_paused(threading.Event(), None) is False

    def test_blocks_until_resumed(self, monkeypatch):
        monkeypatch.setattr(engine, "PAUSE_POLL_S", 0.01)
        pause = threading.Event()
        pause.set()
        announced = []
        threading.Timer(0.15, pause.clear).start()
        started = time.monotonic()
        assert engine.wait_while_paused(pause, None, on_paused=lambda: announced.append(1))
        assert time.monotonic() - started >= 0.1
        assert announced == [1]

    def test_cancel_while_paused_raises(self, monkeypatch):
        monkeypatch.setattr(engine, "PAUSE_POLL_S", 0.01)
        pause, cancel = threading.Event(), threading.Event()
        pause.set()
        threading.Timer(0.05, cancel.set).start()
        with pytest.raises(engine.DownloadCancelled):
            engine.wait_while_paused(pause, cancel)


class TestPresetPresentation:
    def test_every_preset_has_a_badge_hint_and_group(self):
        for preset in formats.ALL_PRESETS:
            assert formats.preset_badge(preset)
            assert formats.preset_hint(preset)
            assert formats.preset_group(preset) in ("Automatic", "Fixed resolution", "Audio only")

    @pytest.mark.parametrize(
        ("label", "height", "badge"),
        [
            ("2160p (4K)", 2160, "4K"),
            ("1440p (2K)", 1440, "2K"),
            ("1080p (Full HD)", 1080, "FHD"),
            ("720p (HD)", 720, "HD"),
            ("480p", 480, "SD"),
            ("Best available", 0, "MAX"),
            ("Audio only (MP3)", 0, "MP3"),
        ],
    )
    def test_height_and_badge(self, label, height, badge):
        preset = preset_by_label(label)
        assert formats.preset_height(preset) == height
        assert formats.preset_badge(preset) == badge


def _info():
    def v(height, vcodec, size):
        return {"vcodec": vcodec, "acodec": "none", "height": height, "filesize": size,
                "tbr": height}

    return {
        "duration": 100,
        "formats": [
            v(360, "avc1.4d401e", 3_000_000),
            v(720, "avc1.64001f", 10_000_000),
            v(720, "vp9", 8_000_000),
            v(1080, "vp9", 20_000_000),
            {"vcodec": "none", "acodec": "mp4a.40.2", "abr": 128, "filesize": 1_600_000},
            {"vcodec": "none", "acodec": "opus", "abr": 160, "filesize": 2_000_000},
        ],
    }


class TestEstimate:
    def test_max_height(self):
        assert formats.max_height(_info()) == 1080
        assert formats.max_height({}) == 0

    def test_fixed_resolution_prefers_h264(self):
        est = formats.estimate(_info(), preset_by_label("720p (HD)"))
        assert est.height == 720
        assert est.size_bytes == 10_000_000 + 1_600_000  # avc1 video + mp4a audio
        assert not est.capped

    def test_capped_when_video_is_smaller_than_preset(self):
        est = formats.estimate(_info(), preset_by_label("2160p (4K)"))
        assert est.capped
        assert est.height == 1080

    def test_best_available_takes_the_tallest(self):
        est = formats.estimate(_info(), preset_by_label("Best available"))
        assert est.height == 1080
        assert est.size_bytes == 20_000_000 + 2_000_000

    def test_smallest_file(self):
        est = formats.estimate(_info(), preset_by_label("Smallest file"))
        assert est.height == 360

    def test_audio_presets(self):
        m4a = formats.estimate(_info(), preset_by_label("Audio only (M4A)"))
        assert m4a.size_bytes == 1_600_000
        mp3 = formats.estimate(_info(), preset_by_label("Audio only (MP3)"))
        assert mp3.size_bytes == 192 * 125 * 100  # 192 kbps for 100 s

    def test_size_falls_back_to_bitrate(self):
        info = {"duration": 10, "formats": [
            {"vcodec": "avc1", "acodec": "mp4a", "height": 360, "tbr": 800},
        ]}
        est = formats.estimate(info, preset_by_label("360p"))
        assert est.size_bytes == 800 * 125 * 10

    def test_no_formats(self):
        assert formats.estimate({}, preset_by_label("720p (HD)")) == formats.PresetEstimate()


def test_bot_check_is_explained():
    msg = "ERROR: [youtube] id: Sign in to confirm you’re not a bot. Use --cookies"
    assert engine.explain_error(msg, has_ffmpeg=True) == engine.BOT_CHECK_HINT
    assert engine.explain_error("other", has_ffmpeg=True) == "other"
