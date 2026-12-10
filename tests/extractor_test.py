"""extractor 模块测试：页面链接提取的「门控」与「分支」逻辑。

不依赖真实网络：用 mock 模拟 yt-dlp 返回，验证三类关键分支——
1. 直链 / 无页面提示 / 未知站点 → 静默回退（不触发提取）；
2. 音视频合一的单一直链 → 提取成功，交给现有引擎；
3. 音视频分离流 → 明确提示需要 ffmpeg，绝不产出无声文件。
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from app.core import extractor


def test_looks_like_page():
    assert extractor._looks_like_page("https://www.bilibili.com/video/BV1xx") is True
    assert extractor._looks_like_page("https://youtu.be/abc123") is True
    assert extractor._looks_like_page("https://x.com/file.mp4") is False
    assert extractor._looks_like_page("https://x.com/a.m3u8") is False


def test_apply_browser_cookies_injects_and_falls_back():
    # 指定浏览器 → 注入 cookiesfrombrowser
    opts = {}
    extractor._apply_browser_cookies(opts, "edge")
    assert opts.get("cookiesfrombrowser") == ("edge",)

    # 空浏览器名 → 不注入
    opts = {}
    extractor._apply_browser_cookies(opts, "")
    assert "cookiesfrombrowser" not in opts
    extractor._apply_browser_cookies(opts, None)
    assert "cookiesfrombrowser" not in opts


def test_extract_passes_cookies_browser_to_ydl():
    fake = {
        "title": "会员视频", "ext": "mp4", "url": "https://cdn.x.com/v.mp4",
        "protocol": "https", "acodec": "mp4a.40.2", "vcodec": "avc1.640028",
    }
    ctx = mock.patch.object(extractor.yt_dlp, "YoutubeDL")
    mgr = ctx.__enter__()
    mgr.return_value.__enter__.return_value.extract_info.return_value = fake
    try:
        extractor._extract_sync("https://x.com/watch?v=9", "UA", cookies_browser="edge")
    finally:
        ctx.__exit__(None, None, None)
    opts = mgr.call_args[0][0]
    assert opts.get("cookiesfrombrowser") == ("edge",)


def test_extract_passes_proxy_to_ydl():
    fake = {
        "title": "境外视频", "ext": "mp4", "url": "https://cdn.x.com/v.mp4",
        "protocol": "https",
    }
    ctx = mock.patch.object(extractor.yt_dlp, "YoutubeDL")
    mgr = ctx.__enter__()
    mgr.return_value.__enter__.return_value.extract_info.return_value = fake
    try:
        extractor._extract_sync("https://youtu.be/abc", "UA", proxy="http://127.0.0.1:7890")
    finally:
        ctx.__exit__(None, None, None)
    opts = mgr.call_args[0][0]
    assert opts.get("proxy") == "http://127.0.0.1:7890"


def test_download_passes_proxy_to_ydl():
    # download 走线程池，直接验证 _download_sync 的 opts
    fake = {"title": "x", "ext": "mp4"}
    ctx = mock.patch.object(extractor.yt_dlp, "YoutubeDL")
    mgr = ctx.__enter__()
    inst = mgr.return_value.__enter__.return_value
    inst.extract_info.return_value = fake
    import tempfile

    tmp = tempfile.mkdtemp()
    try:
        extractor._download_sync(
            "https://youtu.be/abc", tmp, None, "UA",
            progress=lambda a, b: None, cancel=lambda: False,
            proxy="socks5://127.0.0.1:1080",
            connections=12,
        )
    finally:
        ctx.__exit__(None, None, None)
    opts = mgr.call_args[0][0]
    assert opts.get("proxy") == "socks5://127.0.0.1:1080"
    assert opts.get("concurrent_fragment_downloads") == 12
    assert opts.get("http_chunk_size") == 10 * 1024 * 1024


def test_try_extract_uses_ttl_cache():
    import asyncio

    extractor._EXTRACT_CACHE.clear()
    fake_ext = extractor.Extraction(ok=False, title="Demo Video", needs_ffmpeg=True)
    with mock.patch.object(extractor, "_extract_sync", return_value=fake_ext) as mocked:
        r1 = asyncio.run(extractor.try_extract("https://www.youtube.com/watch?v=cache123", "UA", proxy="http://127.0.0.1:7897"))
        r2 = asyncio.run(extractor.try_extract("https://www.youtube.com/watch?v=cache123", "UA", proxy="http://127.0.0.1:7897"))
    assert r1.needs_ffmpeg and r2.needs_ffmpeg
    assert mocked.call_count == 1, f"expected cached hit, got {mocked.call_count}"


def _mock_ydl(info: dict):
    ctx = mock.patch.object(extractor.yt_dlp, "YoutubeDL")
    mgr = ctx.__enter__()
    mgr.return_value.__enter__.return_value.extract_info.return_value = info
    return ctx


def test_combined_stream_extracts_url():
    fake = {
        "title": "测试视频", "ext": "mp4", "url": "https://cdn.x.com/v.mp4?t=1",
        "protocol": "https", "acodec": "mp4a.40.2", "vcodec": "avc1.640028",
        "http_headers": {"Referer": "https://x.com/", "User-Agent": "UA"},
    }
    ctx = _mock_ydl(fake)
    try:
        r = extractor._extract_sync("https://x.com/watch?v=1", "UA")
    finally:
        ctx.__exit__(None, None, None)
    assert r.ok is True
    assert r.url == "https://cdn.x.com/v.mp4?t=1"
    assert r.filename == "测试视频.mp4"
    assert r.headers.get("Referer") == "https://x.com/"
    assert r.kind == "http"


def test_split_stream_needs_ffmpeg():
    fake = {
        "title": "分离流", "ext": "mp4", "url": "", "protocol": "https",
        "acodec": "mp4a.40.2", "vcodec": "av01.0.08M",
        "formats": [
            {"url": "https://x.com/a.mp4", "acodec": "none", "vcodec": "avc1"},
            {"url": "https://x.com/b.m4a", "acodec": "mp4a.40.2", "vcodec": "none"},
        ],
    }
    ctx = _mock_ydl(fake)
    try:
        r = extractor._extract_sync("https://x.com/watch?v=2", "UA")
    finally:
        ctx.__exit__(None, None, None)
    assert r.ok is False
    assert r.needs_ffmpeg is True
    assert "ffmpeg" in r.error


def test_audio_only_never_selected():
    """带 url 但只有纯音频(m4a)时，绝不能当成「音视频合一」下出去。"""
    fake = {
        "title": "纯音频陷阱", "ext": "m4a", "url": "", "protocol": "https",
        "acodec": "mp4a.40.2", "vcodec": "none",
        "formats": [{"url": "https://x.com/only.m4a", "acodec": "mp4a.40.2", "vcodec": "none"}],
    }
    ctx = _mock_ydl(fake)
    try:
        r = extractor._extract_sync("https://x.com/watch?v=3", "UA")
    finally:
        ctx.__exit__(None, None, None)
    assert r.ok is False
    assert r.needs_ffmpeg is True


def test_download_cancel_interrupts():
    """秒停：cancel() 返回 True 时，progress hook 抛异常立即中断下载。"""
    import tempfile

    class FakeYDL:
        def __init__(self, opts):
            self._hook = opts.get("progress_hooks", [None])[0]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def add_default_info_extractors(self):
            pass

        def extract_info(self, url, download=True):
            for i in range(3):
                self._hook({"status": "downloading", "downloaded_bytes": i * 100, "total_bytes": 1000})
            return {"title": "x", "ext": "mp4"}

    cancel = mock.Mock(side_effect=[False, False, True])
    prog = mock.Mock()
    d = tempfile.mkdtemp()
    with mock.patch.object(extractor.yt_dlp, "YoutubeDL", FakeYDL):
        r = extractor._download_sync("https://x.com/watch?v=9", d, None, "UA", prog, cancel)
    assert r.ok is False
    assert "已取消" in r.error
    assert cancel.call_count == 3


def test_download_missing_ffmpeg():
    """无 ffmpeg 时（_FFMPEG=None）下载应明确报错而非静默失败。"""
    import tempfile

    saved = extractor._FFMPEG
    extractor._FFMPEG = None
    try:
        r = extractor._download_sync("https://x.com/watch", tempfile.mkdtemp(), None, "UA",
                                     mock.Mock(), mock.Mock())
        assert r.ok is False
        assert "ffmpeg" in r.error
    finally:
        extractor._FFMPEG = saved


def test_is_youtube_host_detection():
    assert extractor._is_youtube("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is True
    assert extractor._is_youtube("https://youtu.be/dQw4w9WgXcQ") is True
    assert extractor._is_youtube("https://music.youtube.com/watch?v=abc") is True
    assert extractor._is_youtube("https://www.bilibili.com/video/BV1xx") is False
    assert extractor._is_youtube("https://x.com/watch?v=1") is False


def test_youtube_guest_no_cookies_first_and_fallback_on_auth_error():
    import tempfile

    cookie_txt = Path(tempfile.gettempdir()) / "ferry_test_cookies.txt"
    cookie_txt.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

    calls = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            calls.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            if len(calls) == 1:
                raise RuntimeError("Sign in to confirm you're not a bot")
            return {
                "title": "YT Demo",
                "ext": "mp4",
                "thumbnail": "https://i.ytimg.com/vi/abc/hqdefault.jpg",
                "duration": 125,
                "uploader": "Demo Channel",
                "formats": [
                    {"url": "https://v/1080.mp4", "vcodec": "avc1", "acodec": "none", "height": 1080},
                    {"url": "https://v/720.mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720},
                ],
            }

    saved_ffmpeg = extractor._FFMPEG
    extractor._FFMPEG = "ffmpeg"
    try:
        with mock.patch.object(extractor.yt_dlp, "YoutubeDL", FakeYDL):
            res = extractor._extract_sync(
                "https://www.youtube.com/watch?v=abc",
                "UA",
                cookies_browser="edge",
                cookie_file=str(cookie_txt),
                youtube_guest=True,
            )
        assert len(calls) == 2
        assert calls[0].get("extractor_args", {}).get("youtube", {}).get("player_client")
        assert "cookiefile" not in calls[0] and "cookiesfrombrowser" not in calls[0]
        assert calls[1].get("cookiefile") == str(cookie_txt)
        assert res.needs_ffmpeg is True
        assert res.is_youtube is True
        assert res.used_guest is False
        assert res.qualities == [1080, 720]
        assert res.uploader == "Demo Channel"
    finally:
        extractor._FFMPEG = saved_ffmpeg
        cookie_txt.unlink(missing_ok=True)


def test_download_quality_formats():
    import tempfile

    seen = []

    class FakeYDL:
        def __init__(self, opts):
            seen.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def add_default_info_extractors(self):
            pass

        def extract_info(self, url, download=True):
            return {"title": "qtest", "ext": "m4a"}

    tmp = tempfile.mkdtemp()
    (Path(tmp) / "qtest.m4a").write_bytes(b"audio")
    saved_ffmpeg = extractor._FFMPEG
    extractor._FFMPEG = "ffmpeg"
    try:
        with mock.patch.object(extractor.yt_dlp, "YoutubeDL", FakeYDL):
            extractor._download_sync(
                "https://www.youtube.com/watch?v=q1",
                tmp,
                None,
                "UA",
                progress=lambda a, b, c=0: None,
                cancel=lambda: False,
                quality="1080",
            )
            extractor._download_sync(
                "https://www.youtube.com/watch?v=q2",
                tmp,
                None,
                "UA",
                progress=lambda a, b, c=0: None,
                cancel=lambda: False,
                quality="audio",
            )
        assert "height<=1080" in seen[0]["format"]
        assert seen[0].get("merge_output_format") == "mp4"
        assert seen[1]["format"] == "ba[ext=m4a]/ba/b"
        assert "merge_output_format" not in seen[1]
    finally:
        extractor._FFMPEG = saved_ffmpeg


if __name__ == "__main__":
    import traceback

    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception:
                print(f"FAIL {name}")
                traceback.print_exc()
