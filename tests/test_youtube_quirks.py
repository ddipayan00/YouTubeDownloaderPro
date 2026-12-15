"""JavaScript-runtime discovery, the warning yt-dlp repeats, and HTTP 403 retries."""

from __future__ import annotations

import stat
import sys
import threading

import pytest

from ytdpro.core import engine
from ytdpro.core.formats import preset_by_label
from ytdpro.core.tasks import DownloadTask, TaskStatus


@pytest.fixture(autouse=True)
def _fresh_runtime_cache():
    engine.find_js_runtimes.cache_clear()
    yield
    engine.find_js_runtimes.cache_clear()


def _fake_exe(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / name
    exe.write_text("#!/bin/sh\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


class TestJsRuntimes:
    @pytest.mark.skipif(sys.platform == "win32", reason="nvm's layout is Unix-only")
    def test_finds_nvm_node_outside_path(self, tmp_path, monkeypatch):
        monkeypatch.setattr(engine.shutil, "which", lambda _name: None)
        monkeypatch.setattr(engine.Path, "home", classmethod(lambda cls: tmp_path))
        monkeypatch.delenv("NVM_DIR", raising=False)
        # Only look inside the fake home: CI machines have their own node.
        search = engine._js_search_dirs
        monkeypatch.setattr(engine, "_js_search_dirs",
                            lambda: [d for d in search() if tmp_path in d.parents])
        _fake_exe(tmp_path / ".nvm/versions/node/v18.2.0/bin", "node")
        newest = _fake_exe(tmp_path / ".nvm/versions/node/v24.18.0/bin", "node")
        assert engine.find_js_runtimes() == {"node": {"path": str(newest)}}

    def test_deno_is_preferred(self, tmp_path, monkeypatch):
        paths = {"deno": "/x/deno", "node": "/x/node"}
        monkeypatch.setattr(engine.shutil, "which", paths.get)
        runtimes = engine.find_js_runtimes()
        assert list(runtimes) == ["deno", "node"]
        assert engine.describe_js_runtime() == "deno (/x/deno)"

    def test_options_carry_runtimes_only_when_found(self, monkeypatch):
        monkeypatch.setattr(engine, "find_js_runtimes", lambda: {})
        assert "js_runtimes" not in engine._base_options(None)
        monkeypatch.setattr(engine, "find_js_runtimes", lambda: {"node": {"path": "/n"}})
        assert engine._base_options(None)["js_runtimes"] == {"node": {"path": "/n"}}


def test_runtime_warning_is_said_once(monkeypatch):
    monkeypatch.setattr(engine, "_js_hint_shown", threading.Event())
    lines: list[str] = []
    logger = engine._YdlLogger(lines.append)
    for _ in range(3):
        logger.warning("[youtube] No supported JavaScript runtime could be found. Only deno …")
    logger.warning("something else")
    assert lines == [f"Warning: {engine.JS_RUNTIME_HINT}", "Warning: something else"]


class TestForbidden:
    def test_detects_403(self):
        assert engine.is_forbidden("ERROR: unable to download video data: "
                                   "HTTP Error 403: Forbidden")
        assert not engine.is_forbidden("HTTP Error 404: Not Found")

    def test_explained(self, monkeypatch):
        monkeypatch.setattr(engine, "find_js_runtimes", lambda: {"node": {"path": "/n"}})
        msg = engine.explain_error("HTTP Error 403: Forbidden", has_ffmpeg=True)
        assert msg == engine.FORBIDDEN_HINT

    @staticmethod
    def _fake_ydl(monkeypatch, failures: int):
        calls = []

        class FakeYDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download):
                calls.append(url)
                if len(calls) <= failures:
                    raise Exception("ERROR: unable to download video data: "
                                    "HTTP Error 403: Forbidden")
                return {"requested_downloads": [{"filepath": "/tmp/v.mp4"}]}

        monkeypatch.setattr(engine.yt_dlp, "YoutubeDL", FakeYDL)
        monkeypatch.setattr(engine, "FORBIDDEN_BACKOFF_S", 0.0)
        return calls

    def test_retries_then_succeeds(self, monkeypatch, tmp_path):
        calls = self._fake_ydl(monkeypatch, failures=2)
        lines, phases = [], []
        path = engine.download(DownloadTask(url="https://y/1"), tmp_path,
                               preset_by_label("Best available"), log_callback=lines.append,
                               on_progress=lambda p: phases.append(p.status))
        assert path == "/tmp/v.mp4"
        assert len(calls) == 3
        assert sum("HTTP 403" in line for line in lines) == 2
        assert TaskStatus.FETCHING in phases

    def test_gives_up_with_a_clear_error(self, monkeypatch, tmp_path):
        calls = self._fake_ydl(monkeypatch, failures=99)
        with pytest.raises(RuntimeError, match="HTTP 403"):
            engine.download(DownloadTask(url="https://y/1"), tmp_path,
                            preset_by_label("Best available"))
        assert len(calls) == 1 + engine.FORBIDDEN_RETRIES

    def test_cancel_during_backoff(self, monkeypatch, tmp_path):
        self._fake_ydl(monkeypatch, failures=99)
        monkeypatch.setattr(engine, "FORBIDDEN_BACKOFF_S", 30.0)
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        with pytest.raises(engine.DownloadCancelled):
            engine.download(DownloadTask(url="https://y/1"), tmp_path,
                            preset_by_label("Best available"), cancel_event=cancel)


class TestCookies:
    @pytest.fixture(autouse=True)
    def _reset(self):
        yield
        engine.set_cookie_source(engine.CookieSource())

    def test_off_by_default(self):
        opts = engine._base_options(None)
        assert "cookiesfrombrowser" not in opts and "cookiefile" not in opts

    def test_browser(self):
        engine.set_cookie_source(engine.CookieSource(browser="firefox"))
        assert engine._base_options(None)["cookiesfrombrowser"] == ("firefox",)

    def test_file_must_exist(self, tmp_path):
        missing = engine.CookieSource(file=str(tmp_path / "nope.txt"))
        assert missing.options() == {}
        jar = tmp_path / "cookies.txt"
        jar.write_text("# Netscape HTTP Cookie File\n")
        engine.set_cookie_source(engine.CookieSource(file=str(jar)))
        opts = engine.build_download_options(preset_by_label("Best available"), tmp_path)
        assert opts["cookiefile"] == str(jar)

    def test_bot_check_points_at_the_setting(self):
        raw = "ERROR: [youtube] x: Sign in to confirm you’re not a bot."
        assert "Sign-in cookies" in engine.explain_error(raw, has_ffmpeg=True)
        engine.set_cookie_source(engine.CookieSource(browser="chrome"))
        assert "signed in" in engine.explain_error(raw, has_ffmpeg=True)
        assert "Chrome" in engine.explain_error(raw, has_ffmpeg=True)

    def test_unreadable_browser_cookies(self):
        engine.set_cookie_source(engine.CookieSource(browser="brave"))
        msg = engine.explain_error("could not find brave cookies database in /x",
                                   has_ffmpeg=True)
        assert msg.startswith("Could not read your sign-in cookies")
        assert "Brave's cookie store was not found" in msg


class TestCookieFallback:
    @pytest.fixture(autouse=True)
    def _reset(self):
        engine.set_cookie_source(engine.CookieSource(browser="chrome"))
        yield
        engine.set_cookie_source(engine.CookieSource())

    def _fake(self, monkeypatch, error: str):
        seen = []

        class FakeYDL:
            def __init__(self, options):
                self.options = options
                seen.append(dict(options))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download):
                if "cookiesfrombrowser" in self.options:
                    raise Exception(error)
                return {"title": "ok"}

        monkeypatch.setattr(engine.yt_dlp, "YoutubeDL", FakeYDL)
        return seen

    def test_unreadable_cookies_fall_back_once(self, monkeypatch):
        seen = self._fake(monkeypatch, "ERROR: ERROR: secretstorage not available as the "
                                       "`secretstorage` module is not installed")
        lines: list[str] = []
        assert engine.fetch_video_info("https://y/1", log_callback=lines.append)["title"] == "ok"
        assert "cookiesfrombrowser" in seen[0] and "cookiesfrombrowser" not in seen[1]
        assert len(lines) == 1 and "keyring" in lines[0]
        engine.fetch_video_info("https://y/2", log_callback=lines.append)
        assert len(lines) == 1  # the same problem is only reported once

    def test_bot_check_mentions_the_cookie_problem(self, monkeypatch):
        self._fake(monkeypatch, "secretstorage not available")
        engine.fetch_video_info("https://y/1")
        msg = engine.explain_error("Sign in to confirm you’re not a bot", has_ffmpeg=True)
        assert "could not be used" in msg and "keyring" in msg

    def test_other_errors_are_not_swallowed(self, monkeypatch):
        self._fake(monkeypatch, "HTTP Error 404: Not Found")
        with pytest.raises(engine.MetadataError, match="404"):
            engine.fetch_video_info("https://y/1")


def test_repeated_error_prefix_is_trimmed():
    assert engine.explain_error("ERROR: ERROR: boom", has_ffmpeg=True) == "boom"
