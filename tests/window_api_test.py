"""回归测试：js_api 对象只能暴露方法。

pywebview 暴露 `js_api` 时会递归遍历对象的**所有非私有属性**
（webview/util.py 的 get_functions 自我递归）。一旦把 Window、Form 这类
对象挂在 api 上，遍历会一路爬进 WinForms/WebView2/COM，并在持有 GIL 的
同时向 UI 线程索取 COM 属性 —— 两边互等，进程直接「无响应」。

这个坑的症状是概率性的：页面加载够快时，遍历发生在 native 还没填充之前，
表面正常；慢一点就必卡。所以必须用测试把约束焊死。
"""
from __future__ import annotations

import inspect
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("FERRY_DATA_DIR", str(ROOT / "tests" / "_unit_data"))
os.environ.setdefault("FERRY_TEST_MODE", "1")
sys.path[:0] = [str(ROOT / "server"), str(ROOT)]

import desktop  # noqa: E402
from desktop import WindowApi  # noqa: E402


class DesktopStartupTests(unittest.TestCase):
    def test_occupied_port_is_not_reused(self):
        with socket.socket() as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            self.assertNotEqual(desktop.free_port(port), port)

    def test_readiness_uses_local_ping_without_system_proxy(self):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        with patch("urllib.request._opener", None), \
                patch("urllib.request.getproxies", side_effect=AssertionError("proxy lookup")), \
                patch("urllib.request.OpenerDirector.open", return_value=response) as opened:
            self.assertTrue(desktop.wait_ready("http://127.0.0.1:8899/", timeout=0.5))
            self.assertEqual(opened.call_args.args[0], "http://127.0.0.1:8899/api/system/ping")

    def test_cache_collision_does_not_abort_before_server_start(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(desktop, "DATA_DIR", Path(tmp)), \
                patch.dict(os.environ):
            os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
            occupied = Path(tmp) / "webview缓存"
            occupied.write_bytes(b"unchanged")
            desktop._prepare_webview_cache()
            self.assertNotIn("WEBVIEW2_USER_DATA_FOLDER", os.environ)
            self.assertEqual(occupied.read_bytes(), b"unchanged")
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = tmp
            desktop._prepare_webview_cache()
            self.assertEqual(os.environ["WEBVIEW2_USER_DATA_FOLDER"], tmp)


class WindowApiExposureTests(unittest.TestCase):
    def test_no_public_object_attributes(self) -> None:
        api = WindowApi()
        offenders = []
        for name in dir(api):
            if name.startswith("_"):
                continue  # pywebview 会跳过下划线开头的成员
            attr = getattr(api, name)
            if inspect.ismethod(attr) or inspect.isfunction(attr):
                continue
            offenders.append(name)
        self.assertEqual(offenders, [], f"js_api 上暴露了对象属性，会导致启动卡死：{offenders}")

    def test_window_reference_is_private(self) -> None:
        api = WindowApi()
        self.assertFalse(hasattr(api, "window"), "窗口引用必须是 _window（私有），否则会被递归序列化")
        self.assertTrue(hasattr(api, "_window"))


if __name__ == "__main__":
    unittest.main()
