"""The Android app's download planning, which is plain Python and runs anywhere."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mobile" / "src"))

from youtubedownloaderpro import downloader as dl  # noqa: E402


def _fmt(fid, vcodec, acodec, height=None, ext="mp4", size=1_000_000):
    return {"format_id": fid, "vcodec": vcodec, "acodec": acodec, "height": height,
            "ext": ext, "filesize": size, "tbr": height or 128, "protocol": "https",
            "url": f"https://example.invalid/{fid}"}


def _info():
    return {
        "id": "abc",
        "duration": 60,
        "formats": [
            _fmt("140", "none", "mp4a.40.2", ext="m4a", size=900_000),
            _fmt("251", "none", "opus", ext="webm", size=1_000_000),
            _fmt("134", "avc1.4d401e", "none", 360, size=3_000_000),
            _fmt("136", "avc1.4d401f", "none", 720, size=9_000_000),
            _fmt("247", "vp9", "none", 720, ext="webm", size=8_000_000),
            _fmt("137", "avc1.640028", "none", 1080, size=20_000_000),
            _fmt("401", "av01.0.13M.08", "none", 2160, size=90_000_000),
        ],
    }


class TestPlan:
    def test_video_is_h264_plus_m4a(self):
        chosen = dl.plan(_info(), dl.quality_by_label("720p · HD"))
        assert [f["format_id"] for f in chosen.streams] == ["136", "140"]
        assert chosen.needs_merge and chosen.ext == "mp4" and chosen.height == 720

    def test_1080_never_takes_av1_or_vp9(self):
        chosen = dl.plan(_info(), dl.QUALITIES[0])
        assert chosen.streams[0]["format_id"] == "137"

    def test_lower_quality_falls_to_the_next_stream_down(self):
        chosen = dl.plan(_info(), dl.quality_by_label("480p"))
        assert chosen.streams[0]["format_id"] == "134"

    def test_audio_only(self):
        chosen = dl.plan(_info(), dl.quality_by_label("Audio only · M4A"))
        assert [f["format_id"] for f in chosen.streams] == ["140"]
        assert not chosen.needs_merge and chosen.ext == "m4a"

    def test_single_file_used_when_there_is_nothing_to_merge(self):
        info = {"id": "x", "duration": 10,
                "formats": [_fmt("18", "avc1.42001E", "mp4a.40.2", 360)]}
        chosen = dl.plan(info, dl.quality_by_label("720p · HD"))
        assert [f["format_id"] for f in chosen.streams] == ["18"]
        assert not chosen.needs_merge

    def test_nothing_suitable(self):
        info = {"id": "x", "formats": [_fmt("247", "vp9", "none", 720, ext="webm")]}
        with pytest.raises(RuntimeError):
            dl.plan(info, dl.quality_by_label("720p · HD"))

    def test_estimate_adds_both_streams(self):
        assert dl.estimate_size(_info(), dl.quality_by_label("720p · HD")) == 9_900_000


class TestHelpers:
    def test_default_quality(self):
        assert dl.quality_by_label("nonsense").key == dl.DEFAULT_QUALITY

    def test_unique_path(self, tmp_path):
        assert dl.unique_path(tmp_path, "a", "mp4").name == "a.mp4"
        (tmp_path / "a.mp4").write_bytes(b"")
        (tmp_path / "a (2).mp4").write_bytes(b"")
        assert dl.unique_path(tmp_path, "a", "mp4").name == "a (3).mp4"

    def test_human_units(self):
        assert dl.human_bytes(512) == "512 B"
        assert dl.human_bytes(1536) == "1.5 KB"
        assert dl.human_duration(75) == "1:15"
        assert dl.human_duration(3675) == "1:01:15"

    def test_checkpoint_pause_and_cancel(self):
        controls = dl.Controls.new()
        controls.checkpoint()  # neither: returns at once
        controls.pause.set()
        threading.Timer(0.05, controls.cancel.set).start()
        seen = []
        with pytest.raises(dl.Cancelled):
            controls.checkpoint(on_paused=lambda: seen.append(1))
        assert seen == [1]


class TestFriendlyErrors:
    def test_bot_check(self):
        msg = ("ERROR: [youtube] jNQXAC9IVRw: Sign in to confirm you’re not a bot. "
               "This helps protect our community.")
        assert dl.friendly_error(RuntimeError(msg)) == dl.BOT_CHECK_HINT

    def test_strips_extractor_prefix_and_see_also(self):
        msg = "ERROR: [youtube] abc: Something odd happened. See https://example.invalid"
        assert dl.friendly_error(RuntimeError(msg)) == "Something odd happened"

    def test_known_cases(self):
        assert dl.friendly_error("ERROR: [youtube] x: Private video") == "This video is private."
        assert "connection" in dl.friendly_error("Unable to download webpage: <urlopen error>")
