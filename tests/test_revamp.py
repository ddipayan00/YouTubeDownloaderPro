"""Tests for the logic added with the UI revamp: download extras, history,
link classification and theme colour maths. No network, no widgets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ytdpro.core.engine import DownloadExtras, apply_extras, build_download_options
from ytdpro.core.formats import preset_by_label
from ytdpro.core.history import HistoryEntry, HistoryStore
from ytdpro.ui.common import classify_url, is_youtube_url
from ytdpro.ui.theme import ACCENTS, alpha, build_palette, mix


class TestDownloadExtras:
    def test_defaults_add_nothing(self):
        options = apply_extras({}, DownloadExtras(), audio_only=False, has_ffmpeg=True)
        assert options == {}

    def test_no_per_download_rate_limit(self):
        # The limit is a shared total enforced by the bandwidth governor, because
        # yt-dlp applies its own "ratelimit" per fragment thread.
        assert "ratelimit" not in apply_extras({}, DownloadExtras(), audio_only=False,
                                               has_ffmpeg=False)

    def test_metadata_needs_ffmpeg(self):
        extras = DownloadExtras(embed_metadata=True)
        assert "postprocessors" not in apply_extras({}, extras, audio_only=False,
                                                    has_ffmpeg=False)
        pps = apply_extras({}, extras, audio_only=False, has_ffmpeg=True)["postprocessors"]
        assert pps[0]["key"] == "FFmpegMetadata"
        assert pps[0]["add_chapters"] is True

    def test_subtitles_skip_audio_only(self):
        extras = DownloadExtras(embed_subtitles=True)
        assert "writesubtitles" not in apply_extras({}, extras, audio_only=True, has_ffmpeg=True)
        video = apply_extras({}, extras, audio_only=False, has_ffmpeg=True)
        assert video["writesubtitles"] is True
        assert any(p["key"] == "FFmpegEmbedSubtitle" for p in video["postprocessors"])

    def test_extras_keep_audio_extraction(self):
        options = build_download_options(
            preset_by_label("Audio only (MP3)"),
            Path("/tmp"),
            ffmpeg_location="/usr/bin",
            extras=DownloadExtras(embed_metadata=True),
        )
        keys = [p["key"] for p in options["postprocessors"]]
        assert keys == ["FFmpegExtractAudio", "FFmpegMetadata"]


class TestHistory:
    def test_missing_file_starts_empty(self, tmp_path):
        assert len(HistoryStore(tmp_path / "nope.json")) == 0

    def test_corrupt_file_starts_empty(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text("{not json")
        assert len(HistoryStore(path)) == 0

    def test_round_trip_newest_first(self, tmp_path):
        path = tmp_path / "h.json"
        store = HistoryStore(path)
        store.add(HistoryEntry(title="One", url="u1"))
        store.add(HistoryEntry(title="Two", url="u2"))
        reloaded = HistoryStore(path)
        assert [e.title for e in reloaded.entries] == ["Two", "One"]

    def test_same_file_is_not_duplicated(self, tmp_path):
        store = HistoryStore(tmp_path / "h.json")
        store.add(HistoryEntry(title="A", url="u", path="/x.mp4"))
        store.add(HistoryEntry(title="A again", url="u", path="/x.mp4"))
        assert [e.title for e in store.entries] == ["A again"]

    def test_limit_and_bad_rows(self, tmp_path):
        path = tmp_path / "h.json"
        path.write_text(json.dumps([{"title": "no url"}, {"url": "ok"}, "junk"]))
        assert [e.url for e in HistoryStore(path).entries] == ["ok"]
        store = HistoryStore(tmp_path / "l.json", limit=3)
        for i in range(5):
            store.add(HistoryEntry(title=str(i), url=str(i)))
        assert [e.title for e in store.entries] == ["4", "3", "2"]

    def test_search_remove_clear_replace(self, tmp_path):
        store = HistoryStore(tmp_path / "h.json")
        cats = HistoryEntry(title="Funny Cats", url="https://youtu.be/c")
        store.add(cats)
        store.add(HistoryEntry(title="Lecture", url="https://youtu.be/l", path="/v/notes.mp4"))
        assert [e.title for e in store.search("cats")] == ["Funny Cats"]
        assert [e.title for e in store.search("NOTES")] == ["Lecture"]
        backup = store.entries
        store.remove(store.entries[1])
        assert len(store) == 1
        store.clear()
        assert len(store) == 0
        store.replace(backup)
        assert len(HistoryStore(tmp_path / "h.json")) == 2


class TestLinks:
    @pytest.mark.parametrize(
        ("url", "kind"),
        [
            ("https://www.youtube.com/playlist?list=PL123", "playlist"),
            ("https://www.youtube.com/watch?v=abc&list=PL123", "video"),
            ("https://www.youtube.com/watch?v=abc", "video"),
            ("https://youtu.be/abc?list=PL123", "video"),
            ("https://music.youtube.com/playlist?list=OLAK5", "playlist"),
        ],
    )
    def test_classify(self, url, kind):
        assert classify_url(url) == kind

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("https://www.youtube.com/watch?v=abc", True),
            ("https://youtu.be/abc", True),
            ("https://m.youtube.com/watch?v=abc", True),
            ("https://example.com/watch?v=abc", False),
            ("https://notyoutube.com/x", False),
            ("youtube.com/watch?v=abc", False),
            ("https://youtu.be/abc and more text", False),
        ],
    )
    def test_is_youtube_url(self, text, expected):
        assert is_youtube_url(text) is expected


class TestThemeMaths:
    def test_alpha_formats_qt_argb(self):
        assert alpha("#ff0000", 0.5) == "#80ff0000"
        assert alpha("#00ff00", 1.0) == "#ff00ff00"

    def test_mix_endpoints(self):
        assert mix("#000000", "#ffffff", 0) == "#000000"
        assert mix("#000000", "#ffffff", 1) == "#ffffff"

    @pytest.mark.parametrize("accent", list(ACCENTS))
    @pytest.mark.parametrize("dark", [True, False])
    def test_every_palette_builds(self, accent, dark):
        p = build_palette(dark, accent)
        assert p.is_dark is dark
        assert p.accent in ACCENTS[accent]

    def test_unknown_accent_falls_back(self):
        assert build_palette(True, "Nope").accent_name == "Blue"
