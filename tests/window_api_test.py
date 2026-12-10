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
import sys
import unittest
from pathlib import Path

os.environ.setdefault("FERRY_DATA_DIR", str(Path(r"D:\多程下载器\tests\_unit_data")))
os.environ.setdefault("FERRY_TEST_MODE", "1")
sys.path.insert(0, r"D:\多程下载器\server")
sys.path.insert(0, r"D:\多程下载器")

from desktop import WindowApi  # noqa: E402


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
